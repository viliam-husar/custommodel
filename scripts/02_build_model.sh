#!/usr/bin/env bash
# Learn the bike speed custom model from matched.csv.
#
# Usage:
#   scripts/02_build_model.sh [matched.csv] [outdir]
set -euo pipefail

MATCHED="${1:-data/out/matched.csv}"
OUTDIR="${2:-data/out}"

python3 -m pip install -q -e . >/dev/null 2>&1 || true

PYTHONPATH=src python3 -m customspeed.cli build "$MATCHED" --outdir "$OUTDIR"

echo
echo "Next: copy $OUTDIR/bike-learned.json into custom_models/ and route with"
echo "  config/config-bike-learned.yml"
