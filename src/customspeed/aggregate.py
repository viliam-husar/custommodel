"""Aggregate clean segments into per-bucket speeds with sparse-data fallback.

The speed we learn for a bucket is the distance-weighted harmonic mean,

    speed = sum(distance) / sum(time)

which is exactly the speed that reproduces the total travel time over all
segments in the bucket -- the physically correct quantity for a routing speed
model (and naturally robust to per-point GPS noise once aggregated).

A full leaf bucket (road_class x surface x slope) can be data-starved over a
~2000 km dataset, so each leaf that the rider actually encountered gets its
speed from the finest level that has enough evidence:

    leaf  ->  road_class+surface  ->  road_class  ->  global
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from .features import (
    BucketKey,
    assign_buckets,
    road_class_group,
    surface_group,
    slope_bucket,
)

FERRY_ENV = "FERRY"


@dataclass
class BucketStat:
    dist_m: float = 0.0
    time_s: float = 0.0

    def add(self, dist_m: float, time_s: float) -> None:
        self.dist_m += dist_m
        self.time_s += time_s

    @property
    def km(self) -> float:
        return self.dist_m / 1000.0

    @property
    def speed_kmh(self) -> float:
        return (self.dist_m / self.time_s * 3.6) if self.time_s > 0 else 0.0


@dataclass
class LearnedSpeed:
    key: BucketKey
    speed_kmh: float
    source_level: str   # where the number actually came from
    own_km: float       # data in this exact leaf (for diagnostics)


@dataclass
class Aggregation:
    leaves: list[LearnedSpeed]
    # observed raw enum members per group, used to synthesise conditions
    road_class_members: dict[str, list[str]]
    surface_members: dict[str, list[str]]
    global_speed_kmh: float
    ferry_speed_kmh: float | None
    push_speed_kmh: float | None      # get_off_bike segments, if any
    total_km: float
    moving_km: float


@dataclass
class AggregateConfig:
    min_km_leaf: float = 3.0          # min km to trust a leaf's own number
    min_km_coarse: float = 1.0        # min km for an intermediate fallback level
    round_to: float = 0.5            # round learned speeds to this (km/h)


def _round(v: float, step: float) -> float:
    return round(v / step) * step


def aggregate(segments: pd.DataFrame,
              cfg: AggregateConfig | None = None) -> Aggregation:
    cfg = cfg or AggregateConfig()

    moving = segments[segments["road_env"].str.upper() != FERRY_ENV]
    moving = moving[~moving["get_off_bike"].astype(bool)]

    # accumulate at every hierarchy level in one pass
    leaf_stats: dict[BucketKey, BucketStat] = {}
    rc_surf: dict[BucketKey, BucketStat] = {}
    rc_only: dict[BucketKey, BucketStat] = {}
    glob = BucketStat()
    rc_members: dict[str, set[str]] = {}
    surf_members: dict[str, set[str]] = {}

    for row in moving.itertuples(index=False):
        key = assign_buckets(row.road_class, row.surface, row.avg_slope)
        leaf_stats.setdefault(key, BucketStat()).add(row.dist_m, row.time_s)
        rc_surf.setdefault(BucketKey(key.road_class, key.surface, "*"),
                           BucketStat()).add(row.dist_m, row.time_s)
        rc_only.setdefault(BucketKey(key.road_class, "*", "*"),
                           BucketStat()).add(row.dist_m, row.time_s)
        glob.add(row.dist_m, row.time_s)
        rc_members.setdefault(key.road_class, set()).add(
            (row.road_class or "").upper())
        surf_members.setdefault(key.surface, set()).add(
            (row.surface or "").upper())

    global_speed = glob.speed_kmh

    def resolve(key: BucketKey) -> LearnedSpeed:
        own = leaf_stats.get(key, BucketStat())
        if own.km >= cfg.min_km_leaf:
            return LearnedSpeed(key, own.speed_kmh, key.level(), own.km)
        cs = rc_surf.get(BucketKey(key.road_class, key.surface, "*"))
        if cs and cs.km >= cfg.min_km_coarse:
            return LearnedSpeed(key, cs.speed_kmh, "road_class+surface", own.km)
        rc = rc_only.get(BucketKey(key.road_class, "*", "*"))
        if rc and rc.km >= cfg.min_km_coarse:
            return LearnedSpeed(key, rc.speed_kmh, "road_class", own.km)
        return LearnedSpeed(key, global_speed, "global", own.km)

    leaves = []
    for key in sorted(leaf_stats, key=lambda k: (-leaf_stats[k].km,)):
        ls = resolve(key)
        ls.speed_kmh = _round(ls.speed_kmh, cfg.round_to)
        leaves.append(ls)

    # ferry & push (get_off_bike) handled as their own rules
    ferry = segments[segments["road_env"].str.upper() == FERRY_ENV]
    ferry_speed = None
    if not ferry.empty and ferry["time_s"].sum() > 0:
        ferry_speed = _round(
            ferry["dist_m"].sum() / ferry["time_s"].sum() * 3.6, cfg.round_to)

    push = segments[segments["get_off_bike"].astype(bool)]
    push_speed = None
    if not push.empty and push["time_s"].sum() > 0:
        push_speed = _round(
            push["dist_m"].sum() / push["time_s"].sum() * 3.6, cfg.round_to)

    return Aggregation(
        leaves=leaves,
        road_class_members={k: sorted(v) for k, v in rc_members.items()},
        surface_members={k: sorted(v) for k, v in surf_members.items()},
        global_speed_kmh=_round(global_speed, cfg.round_to),
        ferry_speed_kmh=ferry_speed,
        push_speed_kmh=push_speed,
        total_km=segments["dist_m"].sum() / 1000.0,
        moving_km=glob.km,
    )
