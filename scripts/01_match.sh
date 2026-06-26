#!/usr/bin/env bash
# Map-match your GPX rides against an OSM extract and produce matched.csv.
#
# Prerequisites:
#   1. GraphHopper 12 master built & installed locally (mvn install) so the
#      12.0-SNAPSHOT artifacts resolve. See java-extractor/pom.xml.
#   2. A regional OSM .pbf (e.g. czech-republic-latest.osm.pbf from Geofabrik).
#   3. The extractor shaded jar built:  (cd java-extractor && mvn -q package)
#
# Usage:
#   scripts/01_match.sh <region.osm.pbf> <gpx-dir> [out.csv]
set -euo pipefail

PBF="${1:?path to .osm.pbf required}"
GPX_DIR="${2:?path to GPX directory required}"
OUT="${3:-data/out/matched.csv}"

JAR="java-extractor/target/gpx-edge-extractor.jar"
if [[ ! -f "$JAR" ]]; then
  echo "Building extractor..." >&2
  (cd java-extractor && mvn -q package)
fi

mkdir -p "$(dirname "$OUT")"

# --elevation enables average_slope (needs network to fetch SRTM tiles once).
java -Xmx8g -jar "$JAR" \
  --pbf "$PBF" \
  --cache graph-cache \
  --profile bike \
  --elevation \
  --out "$OUT" \
  "$GPX_DIR"

echo "Matched edges written to $OUT"
