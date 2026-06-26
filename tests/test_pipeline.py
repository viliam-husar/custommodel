import pandas as pd

from customspeed.aggregate import AggregateConfig, aggregate
from customspeed.features import assign_buckets, slope_bucket, slope_range
from customspeed.segments import FilterConfig, build_segments, haversine_m
from customspeed.synthesize import build_custom_model, build_speed_block


def _rows():
    """Two short straight tracks at known speeds with 1 s sampling."""
    rows = []
    # ~7 m/s (25.2 km/h) on tertiary asphalt flat
    lat = 50.0
    for s in range(30):
        rows.append(dict(gpx="a.gpx", seq=s, time_ms=s * 1000,
                         lat=lat, lon=14.0, road_class="TERTIARY",
                         surface="ASPHALT", road_env="ROAD", avg_slope=0.0,
                         get_off_bike=False))
        lat += 7.0 / 111_320.0
    # a stop in the middle of another track (should be filtered out)
    rows.append(dict(gpx="b.gpx", seq=0, time_ms=0, lat=51.0, lon=14.0,
                     road_class="TRACK", surface="GRAVEL", road_env="ROAD",
                     avg_slope=0.0, get_off_bike=False))
    rows.append(dict(gpx="b.gpx", seq=1, time_ms=30_000, lat=51.0, lon=14.0,
                     road_class="TRACK", surface="GRAVEL", road_env="ROAD",
                     avg_slope=0.0, get_off_bike=False))
    return pd.DataFrame(rows)


def test_haversine_basic():
    assert abs(haversine_m(50, 14, 50, 14)) < 1e-6
    d = haversine_m(50.0, 14.0, 50.0 + 1 / 111_320.0, 14.0)
    assert 0.9 < d < 1.1


def test_stops_and_gaps_filtered():
    seg = build_segments(_rows(), FilterConfig())
    # the b.gpx pair is both a >15 s gap and 0 m -> dropped
    assert (seg["gpx"] == "b.gpx").sum() == 0
    assert (seg["gpx"] == "a.gpx").sum() == 29
    assert abs(seg["speed_kmh"].mean() - 25.2) < 1.0


def test_slope_buckets_partition():
    assert slope_bucket(-10) == "DOWN_STEEP"
    assert slope_bucket(0) == "FLAT"
    assert slope_bucket(7) == "UP"
    assert slope_bucket(20) == "UP_STEEP"
    # ranges must be contiguous and non-overlapping
    assert slope_range("FLAT") == (-2.0, 2.0)
    assert slope_range("DOWN_STEEP")[0] is None
    assert slope_range("UP_STEEP")[1] is None


def test_aggregate_and_model_structure():
    seg = build_segments(_rows(), FilterConfig())
    agg = aggregate(seg, AggregateConfig(min_km_leaf=0.0, min_km_coarse=0.0))
    assert agg.moving_km > 0
    speed = build_speed_block(agg)
    # first statement is the ceiling
    assert speed[0]["if"] == "true"
    ceiling = float(speed[0]["limit_to"])
    # every limit_to numeric value stays under the ceiling (so limit_to pins it)
    for st in speed:
        v = st.get("limit_to")
        try:
            assert float(v) <= ceiling
        except ValueError:
            pass  # symbolic e.g. "ferry_speed"
    # last statement is the wrong-way safeguard (its own block)
    assert speed[-1] == {"if": "!bike_access && backward_bike_access",
                         "limit_to": "6"}
    # the learned chain sits between the ceiling and the safeguard and is a
    # single if / else_if* / else block -> exactly one opening `if`
    chain = speed[1:-1]
    ifs = [s for s in chain if "if" in s]
    assert len(ifs) == 1
    assert any("else" in s for s in chain)


def test_model_has_priority_and_speed():
    seg = build_segments(_rows(), FilterConfig())
    agg = aggregate(seg, AggregateConfig(min_km_leaf=0.0, min_km_coarse=0.0))
    model = build_custom_model(agg)
    assert "priority" in model and "speed" in model
    # routable model must not contain helper comment keys
    for st in model["speed"]:
        assert "__comment" not in st


def test_bucket_fallback_levels():
    k = assign_buckets("TERTIARY", "ASPHALT", 0.0)
    assert k.road_class == "TERTIARY" and k.surface == "SMOOTH_PAVED"
    assert k.level() == "leaf"
    assert k.coarser().level() == "road_class+surface"
    assert k.coarser().coarser().level() == "road_class"
    assert k.coarser().coarser().coarser().level() == "global"
