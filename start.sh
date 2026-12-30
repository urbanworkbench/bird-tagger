#!/bin/bash
# Bird Photo Review — setup (first run) and start the checker/server in the background.
set -euo pipefail
cd "$(dirname "$0")"

if ! python3 -B -c "import sys; sys.path.insert(0, 'tools'); import pipeline as p; p.ensure_library(); raise SystemExit(0 if (p.DATA / 'work.json').exists() and (p.DATA / 'scores.json').exists() else 1)"; then
  echo "First-time setup: importing eBird, scanning photos, matching bursts, building thumbnails…"
  python3 tools/pipeline.py ebird
  python3 tools/pipeline.py scan
  python3 tools/pipeline.py match
  python3 tools/pipeline.py thumbs
fi

exec ./check.sh
