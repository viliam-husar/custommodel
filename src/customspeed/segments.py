"""Turn matched per-observation rows into clean moving-speed segments.

The Java extractor emits one row per matched GPS observation, in track order:

    gpx, seq, time_ms, lat, lon, edge, road_class, surface, road_env,
    avg_slope, edge_dist_m, get_off_bike

Here we reconstruct the segment between each pair of consecutive observations
(within one track), compute its length and duration, and derive an observed
speed. Stops (red lights, breaks) and GPS noise are filtered out so the learned
speed reflects *moving* riding speed, which is what the routing speed model
should represent. Intersection/stop delay is intentionally not baked into the
per-edge speed.

Each surviving segment is attributed to the OSM attributes of its *starting*
observation's edge (with dense GPS sampling the start and end share the same
edge the vast majority of the time).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import pandas as pd

EARTH_RADIUS_M = 6_371_000.0


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = (math.sin(dphi / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2)
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


@dataclass(frozen=True)
class FilterConfig:
    min_moving_kmh: float = 3.0      # below this -> treated as stopped, dropped
    max_plausible_kmh: float = 80.0  # above this -> GPS spike, dropped
    max_gap_s: float = 15.0          # recording pause / teleport, dropped
    min_dt_s: float = 0.2            # below this dt is too noisy to trust
    min_dist_m: float = 0.5          # below this distance is GPS jitter


def build_segments(rows: pd.DataFrame,
                   cfg: FilterConfig | None = None) -> pd.DataFrame:
    """Return a DataFrame of clean segments with columns:

        gpx, dist_m, time_s, speed_kmh, road_class, surface, road_env,
        avg_slope, get_off_bike

    Only moving, plausible, gap-free segments are kept.
    """
    cfg = cfg or FilterConfig()
    required = {"gpx", "seq", "time_ms", "lat", "lon",
                "road_class", "surface", "road_env", "avg_slope"}
    missing = required - set(rows.columns)
    if missing:
        raise ValueError(f"matched rows missing columns: {sorted(missing)}")

    if "get_off_bike" not in rows.columns:
        rows = rows.assign(get_off_bike=False)

    rows = rows.sort_values(["gpx", "seq"]).reset_index(drop=True)

    out = []
    for gpx, g in rows.groupby("gpx", sort=False):
        g = g.reset_index(drop=True)
        lat = g["lat"].to_numpy()
        lon = g["lon"].to_numpy()
        t_ms = g["time_ms"].to_numpy()
        seq = g["seq"].to_numpy()
        for i in range(len(g) - 1):
            # require contiguous observations (no dropped/outlier point between)
            if seq[i + 1] != seq[i] + 1:
                continue
            dt_s = (t_ms[i + 1] - t_ms[i]) / 1000.0
            if not (cfg.min_dt_s <= dt_s <= cfg.max_gap_s):
                continue
            dist_m = haversine_m(lat[i], lon[i], lat[i + 1], lon[i + 1])
            if dist_m < cfg.min_dist_m:
                continue
            speed_kmh = dist_m / dt_s * 3.6
            if speed_kmh < cfg.min_moving_kmh or speed_kmh > cfg.max_plausible_kmh:
                continue
            r = g.iloc[i]
            out.append((
                gpx, dist_m, dt_s, speed_kmh,
                r["road_class"], r["surface"], r["road_env"],
                float(r["avg_slope"]) if pd.notna(r["avg_slope"]) else 0.0,
                bool(r["get_off_bike"]),
            ))

    return pd.DataFrame(out, columns=[
        "gpx", "dist_m", "time_s", "speed_kmh",
        "road_class", "surface", "road_env", "avg_slope", "get_off_bike",
    ])
