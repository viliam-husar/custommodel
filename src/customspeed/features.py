"""Feature definitions and bucketing for the learned bike speed model.

The learned model expresses speed as a function of three OSM-derived
dimensions that map-matching gives us per edge:

  * ``road_class``     (GraphHopper ``road_class`` encoded value)
  * ``surface``        (GraphHopper ``surface`` encoded value)
  * ``average_slope``  (GraphHopper ``average_slope`` encoded value, in %)

Raw OSM enum values are too fine-grained to learn reliably from ~2000 km, so
we collapse them into a handful of *groups*. Slope is a continuous value that
we cut into ordered buckets. The exact membership of every group is editable
here in one place; nothing downstream hard-codes a road class or surface.

Important: the strings on the right-hand side below are GraphHopper enum
*names* (``RoadClass.name()`` / ``Surface.name()``), i.e. exactly the tokens
you write in a custom-model condition such as ``road_class == TERTIARY``. The
Java extractor emits ``.name()`` for this reason.
"""

from __future__ import annotations

from dataclasses import dataclass

# --- road_class grouping ----------------------------------------------------
# Keys are our group names; values are the raw GraphHopper RoadClass names that
# belong to the group. Anything observed but not listed lands in "OTHER".
ROAD_CLASS_GROUPS: dict[str, list[str]] = {
    "MAJOR": ["TRUNK", "TRUNK_LINK", "PRIMARY", "PRIMARY_LINK",
              "SECONDARY", "SECONDARY_LINK"],
    "TERTIARY": ["TERTIARY", "TERTIARY_LINK"],
    "MINOR": ["RESIDENTIAL", "LIVING_STREET", "UNCLASSIFIED", "SERVICE", "ROAD"],
    "CYCLEWAY": ["CYCLEWAY"],
    "PATH": ["PATH", "TRACK", "FOOTWAY", "PEDESTRIAN", "BRIDLEWAY"],
}

# --- surface grouping -------------------------------------------------------
SURFACE_GROUPS: dict[str, list[str]] = {
    "SMOOTH_PAVED": ["ASPHALT", "CONCRETE", "PAVED"],
    "ROUGH_PAVED": ["PAVING_STONES", "COBBLESTONE", "SETT", "WOOD",
                    "METAL", "UNHEWN_COBBLESTONE"],
    "COMPACTED": ["COMPACTED", "FINE_GRAVEL", "GRAVEL", "PEBBLESTONE"],
    "LOOSE": ["GROUND", "DIRT", "EARTH", "GRASS", "SAND", "MUD", "UNPAVED"],
}

# --- slope buckets (percent grade, signed; negative = downhill) -------------
# Boundaries are the inner cut points; the outer edges are +/- infinity.
# Travel direction matters: the extractor records average_slope oriented along
# the matched direction of travel, so positive really is "uphill for the rider".
SLOPE_BOUNDARIES: list[float] = [-6.0, -2.0, 2.0, 5.0, 9.0]
SLOPE_LABELS: list[str] = [
    "DOWN_STEEP",   # slope < -6
    "DOWN",         # -6 <= slope < -2
    "FLAT",         # -2 <= slope < 2
    "UP_GENTLE",    # 2 <= slope < 5
    "UP",           # 5 <= slope < 9
    "UP_STEEP",     # slope >= 9
]

OTHER_GROUP = "OTHER"


def _invert(groups: dict[str, list[str]]) -> dict[str, str]:
    """raw enum name -> group name lookup."""
    out: dict[str, str] = {}
    for grp, members in groups.items():
        for m in members:
            out[m] = grp
    return out


_ROAD_CLASS_LOOKUP = _invert(ROAD_CLASS_GROUPS)
_SURFACE_LOOKUP = _invert(SURFACE_GROUPS)


def road_class_group(raw: str) -> str:
    return _ROAD_CLASS_LOOKUP.get((raw or "").upper(), OTHER_GROUP)


def surface_group(raw: str) -> str:
    return _SURFACE_LOOKUP.get((raw or "").upper(), OTHER_GROUP)


def slope_bucket(slope_pct: float) -> str:
    """Map a signed percent grade to an ordered bucket label."""
    if slope_pct is None:
        return "FLAT"
    try:
        s = float(slope_pct)
    except (TypeError, ValueError):
        return "FLAT"
    idx = 0
    for b in SLOPE_BOUNDARIES:
        if s < b:
            break
        idx += 1
    return SLOPE_LABELS[idx]


def slope_range(label: str) -> tuple[float | None, float | None]:
    """Return the (lower, upper) percent bounds of a slope bucket.

    ``None`` means unbounded on that side. Used to synthesise the numeric
    custom-model condition, e.g. ``average_slope >= 2 && average_slope < 5``.
    """
    i = SLOPE_LABELS.index(label)
    lower = SLOPE_BOUNDARIES[i - 1] if i > 0 else None
    upper = SLOPE_BOUNDARIES[i] if i < len(SLOPE_BOUNDARIES) else None
    return lower, upper


@dataclass(frozen=True)
class BucketKey:
    """A full leaf bucket over the three learned dimensions."""
    road_class: str   # group name
    surface: str      # group name
    slope: str        # slope label

    def coarser(self) -> "BucketKey | None":
        """Next level up in the fallback hierarchy.

        leaf (rc, surf, slope) -> (rc, surf, *) -> (rc, *, *) -> None (global).
        ``*`` is encoded with the sentinel ``"*"``.
        """
        if self.slope != "*":
            return BucketKey(self.road_class, self.surface, "*")
        if self.surface != "*":
            return BucketKey(self.road_class, "*", "*")
        if self.road_class != "*":
            return BucketKey("*", "*", "*")
        return None

    def level(self) -> str:
        if self.slope != "*":
            return "leaf"
        if self.surface != "*":
            return "road_class+surface"
        if self.road_class != "*":
            return "road_class"
        return "global"


def assign_buckets(road_class_raw: str, surface_raw: str,
                   slope_pct: float) -> BucketKey:
    return BucketKey(
        road_class_group(road_class_raw),
        surface_group(surface_raw),
        slope_bucket(slope_pct),
    )
