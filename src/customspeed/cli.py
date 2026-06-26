"""Command line entry point for the bike speed-model learner.

Subcommands
-----------
build   Read matched observations (CSV from the Java extractor), learn speeds,
        and write the GraphHopper custom model + a human-readable report.
demo    Generate a synthetic matched CSV and run `build` on it, so the whole
        Python pipeline can be exercised without OSM data or the Java step.
"""

from __future__ import annotations

import argparse
import csv
import random
from pathlib import Path

import pandas as pd

from .aggregate import AggregateConfig, aggregate
from .segments import FilterConfig, build_segments
from .synthesize import build_custom_model, build_report, dumps


def _load_rows(csv_path: Path) -> pd.DataFrame:
    df = pd.read_csv(csv_path)
    if "get_off_bike" in df.columns:
        df["get_off_bike"] = (
            df["get_off_bike"].astype(str).str.lower().isin(["1", "true", "yes"]))
    return df


def cmd_build(args: argparse.Namespace) -> int:
    rows = _load_rows(Path(args.matched_csv))
    segments = build_segments(rows, FilterConfig(
        min_moving_kmh=args.min_moving_kmh,
        max_plausible_kmh=args.max_plausible_kmh,
        max_gap_s=args.max_gap_s,
    ))
    if segments.empty:
        print("No usable moving segments after filtering. "
              "Check that the GPX have timestamps and matched successfully.")
        return 2

    agg = aggregate(segments, AggregateConfig(
        min_km_leaf=args.min_km_leaf,
        min_km_coarse=args.min_km_coarse,
        round_to=args.round_to,
    ))

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    full = build_custom_model(agg, include_comments=False, with_priority=True)
    speed_only = build_custom_model(agg, include_comments=False, with_priority=False)

    (outdir / "bike-learned.json").write_text(dumps(full) + "\n")
    (outdir / "speed-rules.json").write_text(dumps(speed_only) + "\n")
    (outdir / "report.md").write_text(build_report(agg) + "\n")

    print(f"Learned from {agg.moving_km:.1f} km of moving data "
          f"({len(agg.leaves)} leaf buckets).")
    print(f"  {outdir/'bike-learned.json'}   (full routable profile model)")
    print(f"  {outdir/'speed-rules.json'}    (speed block only)")
    print(f"  {outdir/'report.md'}           (per-bucket breakdown)")
    return 0


# --- synthetic demo ---------------------------------------------------------
_DEMO_PROFILE = {
    # (road_class, surface): base flat speed km/h
    ("SECONDARY", "ASPHALT"): 27,
    ("TERTIARY", "ASPHALT"): 26,
    ("RESIDENTIAL", "ASPHALT"): 22,
    ("CYCLEWAY", "ASPHALT"): 25,
    ("TRACK", "GRAVEL"): 16,
    ("TRACK", "GROUND"): 12,
    ("PATH", "GROUND"): 10,
}


def _demo_rows(seed: int, km_target: float) -> list[dict]:
    rng = random.Random(seed)
    rows: list[dict] = []
    gpx_idx = 0
    total_km = 0.0
    while total_km < km_target:
        gpx_idx += 1
        gpx = f"ride_{gpx_idx:03d}.gpx"
        (rc, surf), base = rng.choice(list(_DEMO_PROFILE.items()))
        slope = rng.choice([-8, -4, 0, 0, 3, 6, 11])
        # crude physical-ish slope effect on bike speed
        v = base * (1 - 0.07 * slope) if slope > 0 else base * (1 - 0.03 * slope)
        v = max(4.0, min(55.0, v))
        lat, lon, t = 50.0 + gpx_idx * 1e-3, 14.0, 0
        n = rng.randint(60, 220)
        for s in range(n):
            step_m = v / 3.6 * 1.0 * rng.uniform(0.9, 1.1)  # ~1 s sampling
            dlat = step_m / 111_320.0
            lat += dlat
            rows.append(dict(gpx=gpx, seq=s, time_ms=t, lat=lat, lon=lon,
                             edge=s, road_class=rc, surface=surf,
                             road_env="ROAD", avg_slope=slope,
                             edge_dist_m=step_m, get_off_bike="false"))
            t += 1000
            total_km += step_m / 1000.0
    return rows


def cmd_demo(args: argparse.Namespace) -> int:
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    csv_path = outdir / "matched-demo.csv"
    rows = _demo_rows(args.seed, args.km)
    with csv_path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print(f"Wrote synthetic matched data: {csv_path} ({len(rows)} rows)")
    args.matched_csv = str(csv_path)
    return cmd_build(args)


def _add_build_opts(p: argparse.ArgumentParser) -> None:
    p.add_argument("--outdir", default="data/out")
    p.add_argument("--min-moving-kmh", type=float, default=3.0)
    p.add_argument("--max-plausible-kmh", type=float, default=80.0)
    p.add_argument("--max-gap-s", type=float, default=15.0)
    p.add_argument("--min-km-leaf", type=float, default=3.0)
    p.add_argument("--min-km-coarse", type=float, default=1.0)
    p.add_argument("--round-to", type=float, default=0.5)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="customspeed",
                                 description="Learn a GraphHopper bike speed "
                                             "custom model from real rides.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="learn a model from a matched CSV")
    b.add_argument("matched_csv", help="CSV produced by the Java extractor")
    _add_build_opts(b)
    b.set_defaults(func=cmd_build)

    d = sub.add_parser("demo", help="run the pipeline on synthetic data")
    d.add_argument("--km", type=float, default=2000.0)
    d.add_argument("--seed", type=int, default=7)
    _add_build_opts(d)
    d.set_defaults(func=cmd_demo)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
