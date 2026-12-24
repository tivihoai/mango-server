#!/bin/sh
# Mango Server (Linux) — chay tu thu muc code, data o ../data.
# Layout: <root>/server/start_server.sh, <root>/data, log <root>/server.log
# (ban cai dat day du o server-setup/linux/ sinh ban o <root>/start_server.sh
# dung venv rieng; ban nay dung python3 he thong / bien MANGO_PYTHON).
set -eu
CODE_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(dirname -- "$CODE_DIR")
PYTHON=${MANGO_PYTHON:-python3}
HOST=${MANGO_HOST:-127.0.0.1}
PORT=${MANGO_PORT:-8443}
DATA_DIR=${MANGO_DATA_DIR:-"$ROOT/data"}
exec "$PYTHON" "$CODE_DIR/run_server.py" start \
  --data-dir "$DATA_DIR" --host "$HOST" --port "$PORT" \
  >> "$ROOT/server.log" 2>&1
