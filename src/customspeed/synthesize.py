"""Synthesise a GraphHopper 12 custom-model ``speed`` block from learned data.

GraphHopper custom-model speed operators only ever *lower* the running speed
(``limit_to`` = min, ``multiply_by`` = scale). To *set* a learned speed S on a
bucket we therefore (1) open with a ceiling ``{"if":"true","limit_to":MAX}``
where MAX is the fastest learned bucket, then (2) run a single mutually
exclusive ``if / else_if ... / else`` chain whose branches ``limit_to`` each
bucket's learned speed. Because every branch's value is <= MAX, the limit_to
pins the speed exactly.

This mirrors how GraphHopper's own ``bike.json`` works, except the per-edge
``bike_average_speed`` term is replaced by values learned from real rides.
The accessibility (``priority``) block is left as the standard bike one -- we
only customise speed, per the project goal.
"""

from __future__ import annotations

import json

from .aggregate import Aggregation
from .features import slope_range

# Standard GraphHopper bike accessibility block (core/.../custom_models/bike.json).
# Kept verbatim so the produced profile is routable; only `speed` is learned.
STANDARD_BIKE_PRIORITY = [
    {"if": "true", "multiply_by": "bike_priority"},
    {"if": "bike_network == INTERNATIONAL || bike_network == NATIONAL", "multiply_by": "1.4"},
    {"else_if": "bike_network == REGIONAL || bike_network == LOCAL", "multiply_by": "1.2"},
    {"if": "road_environment == FERRY", "multiply_by": "0.5"},
    {"if": "mtb_rating > 2", "multiply_by": "0"},
    {"if": "hike_rating > 1", "multiply_by": "0"},
    {"if": "bike_road_access == NO", "multiply_by": "0"},
    {"if": "!bike_access && (!backward_bike_access || roundabout)", "multiply_by": "0"},
    {"else_if": "!bike_access && backward_bike_access", "multiply_by": "0.2"},
]


def _enum_fragment(ev: str, members: list[str]) -> str:
    members = sorted(set(members))
    if len(members) == 1:
        return f"{ev} == {members[0]}"
    return "(" + " || ".join(f"{ev} == {m}" for m in members) + ")"


def _slope_fragment(label: str) -> str | None:
    lo, hi = slope_range(label)
    parts = []
    if lo is not None:
        parts.append(f"average_slope >= {lo:g}")
    if hi is not None:
        parts.append(f"average_slope < {hi:g}")
    if not parts:
        return None
    return " && ".join(parts)


def build_speed_block(agg: Aggregation) -> list[dict]:
    speeds = [ls.speed_kmh for ls in agg.leaves] + [agg.global_speed_kmh]
    if agg.ferry_speed_kmh:
        speeds.append(agg.ferry_speed_kmh)
    if agg.push_speed_kmh:
        speeds.append(agg.push_speed_kmh)
    ceiling = max([s for s in speeds if s > 0], default=30.0)
    ceiling = float(int(ceiling) + 1)  # round up to a clean integer ceiling

    block: list[dict] = [{"if": "true", "limit_to": f"{ceiling:g}"}]

    chain: list[dict] = []

    def add(cond_key: str, cond: str, speed: float, comment: str | None = None):
        stmt = {cond_key: cond, "limit_to": f"{speed:g}"}
        if comment:
            stmt["__comment"] = comment
        chain.append(stmt)

    first = True

    # get_off_bike (push) takes precedence where present
    if agg.push_speed_kmh:
        add("if", "get_off_bike", agg.push_speed_kmh, "learned pushing speed")
        first = False

    # ferries
    if agg.ferry_speed_kmh:
        add("if" if first else "else_if", "road_environment == FERRY",
            agg.ferry_speed_kmh, "learned ferry speed")
        first = False
    else:
        add("if" if first else "else_if", "road_environment == FERRY",
            0.0, None)
        # defer to GraphHopper's ferry_speed EV instead of a learned constant
        chain[-1]["limit_to"] = "ferry_speed"
        first = False

    # learned leaf buckets
    for ls in agg.leaves:
        rc_members = agg.road_class_members.get(ls.key.road_class, [])
        surf_members = agg.surface_members.get(ls.key.surface, [])
        frags = []
        if rc_members:
            frags.append(_enum_fragment("road_class", rc_members))
        if surf_members:
            frags.append(_enum_fragment("surface", surf_members))
        sf = _slope_fragment(ls.key.slope)
        if sf:
            frags.append(sf)
        if not frags:
            continue
        cond = " && ".join(frags)
        comment = (f"{ls.key.road_class}/{ls.key.surface}/{ls.key.slope} "
                   f"[{ls.source_level}, {ls.own_km:.1f} km]")
        add("if" if first else "else_if", cond, ls.speed_kmh, comment)
        first = False

    # everything else
    chain.append({"else": "", "limit_to": f"{agg.global_speed_kmh:g}",
                  "__comment": "global learned default"})

    # preserve GraphHopper's wrong-way low-speed safeguard
    block.extend(chain)
    block.append({"if": "!bike_access && backward_bike_access", "limit_to": "6"})
    return block


def build_custom_model(agg: Aggregation, *, include_comments: bool = False,
                       with_priority: bool = True) -> dict:
    speed = build_speed_block(agg)
    if not include_comments:
        speed = [{k: v for k, v in s.items() if k != "__comment"} for s in speed]
    model: dict = {}
    if with_priority:
        model["priority"] = STANDARD_BIKE_PRIORITY
    model["speed"] = speed
    return model


def dumps(model: dict) -> str:
    return json.dumps(model, indent=2, ensure_ascii=False)


def build_report(agg: Aggregation) -> str:
    lines = [
        "# Learned bike speed model — report",
        "",
        f"- Total matched (incl. stops/ferry): **{agg.total_km:.1f} km**",
        f"- Moving distance used for learning: **{agg.moving_km:.1f} km**",
        f"- Global learned speed (fallback): **{agg.global_speed_kmh:g} km/h**",
    ]
    if agg.ferry_speed_kmh:
        lines.append(f"- Ferry speed: **{agg.ferry_speed_kmh:g} km/h**")
    if agg.push_speed_kmh:
        lines.append(f"- Pushing (get_off_bike) speed: **{agg.push_speed_kmh:g} km/h**")
    lines += [
        "",
        "| road_class | surface | slope | speed km/h | source | own km |",
        "|---|---|---|---:|---|---:|",
    ]
    for ls in agg.leaves:
        lines.append(
            f"| {ls.key.road_class} | {ls.key.surface} | {ls.key.slope} "
            f"| {ls.speed_kmh:g} | {ls.source_level} | {ls.own_km:.1f} |")
    lines.append("")
    return "\n".join(lines)
