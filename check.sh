#!/bin/bash
# Bird Photo Review — one-step checker for the daily workflow:
#   submit checklist to eBird -> select/edit in ON1 -> export to Incoming Photos -> run this.
# It imports a newer eBird export if one exists (otherwise reuses the cached export),
# OCRs any checklist screenshots in checklist_shots/,
# scans for new/changed photos, matches bursts (carrying earlier confirmations forward),
# builds thumbnails for new photos, updates tagged copies/sidecars/catalog, then opens the review board.
# The review board is started in the background (log: data/server.log) so closing Terminal won't stop it.
set -euo pipefail
cd "$(dirname "$0")"

python3 tools/pipeline.py check "$@"

PORT=$(python3 -c "import json;print(json.load(open('config.json')).get('port',8765))")
URL="http://127.0.0.1:${PORT}/"
CUR_MTIME=$(stat -f %m tools/serve.py)
STATUS_TXT=$(curl -s -m 2 "${URL}api/status" 2>/dev/null || true)
RUNNING_MTIME=""
if [ -n "$STATUS_TXT" ]; then
  RUNNING_MTIME=$(printf '%s' "$STATUS_TXT" | python3 -c "import sys,json;print(json.load(sys.stdin).get('loadedScriptMtime',''))" 2>/dev/null || true)
fi

if [ -n "$STATUS_TXT" ] && [ "$RUNNING_MTIME" = "$CUR_MTIME" ]; then
  echo "Review board is running at ${URL} — data refreshed (reload the tab if it was already open)."
else
  if [ -n "$STATUS_TXT" ]; then
    echo "Restarting the review server to load updated code…"
    ./stop.sh || true
    sleep 0.4
  fi
  mkdir -p data
  nohup python3 tools/serve.py >> data/server.log 2>&1 &
  echo $! > data/server.pid
  ok=0
  for _ in $(seq 1 50); do
    if curl -s -m 1 "${URL}api/status" >/dev/null 2>&1; then ok=1; break; fi
    sleep 0.2
  done
  if [ "$ok" = "1" ]; then
    echo "Review board started in the background at ${URL} (stop it with ./stop.sh)."
  else
    echo "Could not start the review board. Last lines of data/server.log:"
    tail -20 data/server.log 2>/dev/null || true
    exit 1
  fi
fi

[ "${NO_OPEN:-0}" = "1" ] || open "${URL}"
