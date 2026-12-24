#!/bin/sh
# Dung Mango Server (Linux): uu tien systemctl (Server duoi systemd),
# nguoc lai dung dung tien trinh run_server.py co cung data_dir.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
DATA_DIR=${MANGO_DATA_DIR:-"$ROOT/data"}
UNIT=${MANGO_SERVER_SYSTEMD_UNIT:-mangoserver.service}
if command -v systemctl >/dev/null 2>&1 && systemctl cat "$UNIT" >/dev/null 2>&1; then
  exec systemctl stop "$UNIT"
fi
PYTHON=${MANGO_PYTHON:-"$ROOT/venv/bin/python"}
[ -x "$PYTHON" ] || PYTHON=python3
exec "$PYTHON" - "$DATA_DIR" <<'PYEOF'
import os, signal, sys, time
data_dir = sys.argv[1]
def pids():
    out = []
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) == os.getpid():
            continue
        try:
            raw = open("/proc/" + name + "/cmdline", "rb").read()
        except OSError:
            continue
        cmd = raw.replace(b"\x00", b" ").decode("utf-8", "replace")
        if "run_server.py" in cmd and data_dir in cmd:
            out.append(int(name))
    return out
for pid in pids():
    try: os.kill(pid, signal.SIGTERM)
    except OSError: pass
deadline = time.time() + 20
while time.time() < deadline and pids():
    time.sleep(0.5)
for pid in pids():
    try: os.kill(pid, signal.SIGKILL)
    except OSError: pass
PYEOF
