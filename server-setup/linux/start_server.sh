#!/bin/sh
# Mango Server (Linux) — ban o <root>/start_server.sh do installer sinh.
# Chay bang venv rieng, log noi vao <root>/server.log (dashboard doc file nay).
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PYTHON=${MANGO_PYTHON:-"$ROOT/venv/bin/python"}
HOST=${MANGO_HOST:-127.0.0.1}
PORT=${MANGO_PORT:-8443}
DATA_DIR=${MANGO_DATA_DIR:-"$ROOT/data"}
exec "$PYTHON" "$ROOT/server/run_server.py" start \
  --data-dir "$DATA_DIR" --host "$HOST" --port "$PORT" \
  >> "$ROOT/server.log" 2>&1
