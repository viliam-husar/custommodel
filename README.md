# custommodel — learn a GraphHopper 12 bike *speed* model from your real rides

Build the **speed** part of a GraphHopper custom model for cycling, not from a
hand-tuned preset but from your own GPS history. You feed in GPX rides
(~2000 km is plenty), they get map-matched onto OSM, and the tool learns how
fast *you* actually ride as a function of road type, surface, and gradient —
then emits a ready-to-route GraphHopper custom model.

Only the **speed** block is learned. Accessibility (which ways a bike may use)
stays the standard GraphHopper bike `priority` block, so the result is a valid,
routable profile out of the box.

> Target: GraphHopper **12 (master, unreleased)**. In GH 12 there are no more
> "vehicles"/FlagEncoders — a profile is just a name + a custom model over
> encoded values. The shipped `bike.json` sets speed via
> `limit_to: bike_average_speed`; this project replaces that single term with a
> rule set learned from your data.

---

## How it works

```
GPX rides ──▶ [1] Java extractor ──▶ matched.csv ──▶ [2] Python learner ──▶ bike-learned.json
             (GraphHopper map-matching)             (aggregate + synthesise)   (custom model)
```

1. **Match (Java).** `java-extractor/` is a small tool on top of GraphHopper 12
   and its map-matching module. For each GPX it snaps the track to the OSM
   graph and writes one CSV row per GPS point with the matched edge's encoded
   values (`road_class`, `surface`, `road_environment`, `average_slope`,
   `get_off_bike`) plus your original timestamp. GraphHopper's `Observation`
   drops GPX time (it matches on geometry), so we keep the times ourselves and
   re-attach them by observation identity after matching.

2. **Learn (Python).** `src/customspeed/` turns those points into clean
   *moving* segments (stops, pauses and GPS spikes filtered out), computes a
   distance-weighted speed `Σdistance / Σtime` per feature bucket, and
   synthesises the GraphHopper `speed` statements.

### What the speed model looks like

Speed operators in a custom model can only *lower* the running value, so the
learner opens with a ceiling and then pins each bucket with `limit_to`:

```json
{
  "speed": [
    { "if": "true", "limit_to": "34" },
    { "if": "road_environment == FERRY", "limit_to": "ferry_speed" },
    { "else_if": "road_class == TERTIARY && surface == ASPHALT && average_slope >= -2 && average_slope < 2", "limit_to": "26" },
    { "else_if": "(road_class == PATH || road_class == TRACK) && surface == GROUND && average_slope >= 2 && average_slope < 5", "limit_to": "8.5" },
    { "else": "", "limit_to": "17" },
    { "if": "!bike_access && backward_bike_access", "limit_to": "6" }
  ]
}
```

The branches form a single mutually-exclusive `if / else_if* / else` chain over
a partition of (road-class group × surface group × slope bucket), so each edge
matches exactly one rule. See [`examples/`](examples/) for a full ~2000 km
synthetic result and its per-bucket [report](examples/report.md).

### Learned dimensions

Defined (and easily edited) in [`src/customspeed/features.py`](src/customspeed/features.py):

| dimension | groups |
|---|---|
| `road_class` | MAJOR, TERTIARY, MINOR, CYCLEWAY, PATH, OTHER |
| `surface` | SMOOTH_PAVED, ROUGH_PAVED, COMPACTED, LOOSE, OTHER |
| `average_slope` (%) | DOWN_STEEP `<-6`, DOWN, FLAT, UP_GENTLE, UP, UP_STEEP `≥9` |

Buckets with too little data fall back automatically:
`leaf → road_class+surface → road_class → global`. The report shows where each
number came from and how many km backed it.

---

## Quick start (no OSM data needed)

Exercise the whole learner on synthetic rides:

```bash
pip install -e .
python -m customspeed.cli demo --km 2000 --outdir data/out
cat data/out/report.md
pytest -q
```

## Full pipeline (your data)

**Prerequisites**

- Java 17+ and Maven.
- GraphHopper 12 master built locally so the `12.0-SNAPSHOT` artifacts resolve
  (it is not on Maven Central):
  ```bash
  git clone https://github.com/graphhopper/graphhopper
  cd graphhopper && mvn -q -DskipTests install
  ```
  Confirm the snapshot version and, if different, set `<graphhopper.version>`
  in [`java-extractor/pom.xml`](java-extractor/pom.xml).
- A regional OSM extract, e.g. `czech-republic-latest.osm.pbf`
  ([Geofabrik](https://download.geofabrik.de/)).
- Your GPX rides **with timestamps** (Strava/Garmin/Wahoo exports have them).

**Run**

```bash
# 1. map-match GPX -> matched.csv  (builds the extractor jar on first run)
scripts/01_match.sh czech-republic-latest.osm.pbf data/gpx data/out/matched.csv

# 2. learn the model -> data/out/{bike-learned.json, speed-rules.json, report.md}
scripts/02_build_model.sh data/out/matched.csv data/out

# 3. route with it
cp data/out/bike-learned.json custom_models/
java -jar /path/to/graphhopper-web-*.jar server config/config-bike-learned.yml
# profile name: bike_learned  (http://localhost:8989)
```

**Outputs**

- `bike-learned.json` — full routable profile (standard bike priority + learned speed).
- `speed-rules.json` — just the learned `speed` block, to drop into another model.
- `report.md` — per-bucket speeds, data source level, and km of support.

---

## Tuning

`customspeed build` flags (see `--help`):

- `--min-moving-kmh` (3.0) — below this a segment counts as stopped and is dropped.
- `--max-gap-s` (15) — recording pauses longer than this break the segment.
- `--min-km-leaf` (3.0) / `--min-km-coarse` (1.0) — evidence needed before a
  bucket trusts its own number vs. falling back to a coarser one.
- `--round-to` (0.5) — rounding granularity of learned speeds (km/h).

Edit the groups and slope cut points in `features.py` to change granularity.

## Notes & limitations

- **Elevation is required** for `average_slope`. The matcher runs with
  `--elevation` (SRTM, downloaded once). Without it every edge is FLAT and the
  slope dimension collapses.
- The learner models **moving** speed; intersection/stop delay is deliberately
  not folded into per-edge speed (GraphHopper doesn't model it well there).
- Each segment is attributed to its starting observation's edge. With ~1 s GPS
  sampling that's almost always the right edge; very sparse tracks lose accuracy.
- `average_slope` is read in the matched direction of travel, so uphill/downhill
  are learned separately as intended.
- This learns *your* speeds. With one rider's data it encodes your fitness and
  style — which is the point, but don't expect it to generalise to other riders.

## Layout

```
java-extractor/   GraphHopper map-matching -> matched.csv
src/customspeed/  features, segments, aggregate, synthesize, cli
config/           GraphHopper server config for the learned profile
scripts/          01_match.sh, 02_build_model.sh
examples/         committed sample output (synthetic 2000 km)
tests/            pytest suite
```
