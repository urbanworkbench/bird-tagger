#!/bin/bash
# Stop the background Bird Photo Review server (pid file, or whatever listens on the configured port).
cd "$(dirname "$0")"
PORT=$(python3 -c "import json;print(json.load(open('config.json')).get('port',8765))")
STOPPED=0
if [ -f data/server.pid ]; then
  PID=$(cat data/server.pid 2>/dev/null || true)
  if [ -n "${PID:-}" ] && kill "$PID" 2>/dev/null; then
    echo "Stopped review server (pid $PID)."
    STOPPED=1
  fi
  rm -f data/server.pid
fi
for PID in $(lsof -ti tcp:"$PORT" -sTCP:LISTEN 2>/dev/null); do
  if kill "$PID" 2>/dev/null; then
    echo "Stopped review server on port $PORT (pid $PID)."
    STOPPED=1
  fi
done
if [ "$STOPPED" = "0" ]; then
  echo "Review server was not running on port $PORT."
fi
