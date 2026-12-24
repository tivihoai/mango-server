"""Thao tac phia Server cho muc "Quan ly Server" (1.2.3).

- validate_registry_data: kiem tra file registry.json khoi phuc.
- tail_log: doc duoi file log hieu qua (khong load ca file neu lon).
- render_restart_script / schedule_server_restart: ghi + chay script
  khoi dong lai Server. Windows: restart_server.ps1 (powershell -File).
  Linux: restart_server.sh (/bin/sh, start_new_session) — neu bien moi
  truong MANGO_SERVER_SYSTEMD_UNIT dat (vd mangoserver.service) thi
  script goi `systemctl restart <unit>` de systemd quan ly vong doi,
  nguoc lai dung tien trinh run_server.py theo data_dir roi chay
  start_server.sh (hoac python run_server.py truc tiep).
"""
import os
import re
import shlex
import subprocess
import sys

MACHINE_ID_RE = re.compile(r"^mango_[0-9a-f]{12}$")
SECRET_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
REGISTRY_STATUSES = {"pending", "approved", "rejected", "revoked"}
MAX_LOG_LINES = 1000
TAIL_CHUNK = 65536
TAIL_MAX_SCAN = 10 * 1024 * 1024  # doc toi da 10MB tu cuoi de tim N dong
TOTAL_COUNT_MAX_BYTES = 50 * 1024 * 1024


def unwrap_registry_data(data):
    """Lay dict machines tu file registry: chap nhan ca dang phang
    {machine_id: record} va dang boc {"machines": {machine_id: record}}
    (dang file registry.json that ma endpoint GET /api/backup/registry
    tra ve). Tra nguyen data neu khong phai dang boc."""
    if isinstance(data, dict) and isinstance(data.get("machines"), dict):
        return data["machines"]
    return data


def validate_registry_data(data):
    """Kiem tra du lieu registry khoi phuc.
    Tra (True, so_may) neu dat, (False, ly_do) neu khong.
    Quy tac: dict, khong rong; key la machine_id hop le; moi ban ghi
    co machine_id trung key, status hop le, secret_sha256 la hex 64 ky tu.
    Chap nhan ca dang phang va dang boc {"machines": {...}}.
    """
    data = unwrap_registry_data(data)
    if not isinstance(data, dict):
        return False, "File registry phai la JSON object (dict)"
    if not data:
        return False, "File registry rong — khong co may nao"
    for key, rec in data.items():
        if not MACHINE_ID_RE.match(str(key)):
            return False, f"machine_id khong hop le: {key}"
        if not isinstance(rec, dict):
            return False, f"Ban ghi cua {key} phai la object"
        if str(rec.get("machine_id", "")) != str(key):
            return False, (f"Ban ghi cua {key} co machine_id "
                           f"{rec.get('machine_id')} khong trung key")
        if str(rec.get("status", "")) not in REGISTRY_STATUSES:
            return False, (f"May {key} co status khong hop le: "
                           f"{rec.get('status')}")
        if not SECRET_SHA256_RE.match(str(rec.get("secret_sha256", ""))):
            return False, (f"May {key} co secret_sha256 khong hop le "
                           "(phai la hex 64 ky tu)")
    return True, len(data)


def tail_log(path, lines):
    """Doc N dong cuoi cua file log.
    Tra (lines, total_lines, exists). File nho (<=5MB) doc thang;
    file lon doc nguoc tung khoi 64KB tu cuoi (khong load ca file).
    total_lines = -1 khi file qua lon (>50MB) de dem re.
    """
    n = max(1, min(int(lines), MAX_LOG_LINES))
    if not os.path.exists(path):
        return [], 0, False
    size = os.path.getsize(path)
    if size == 0:
        return [], 0, True
    if size <= 5 * 1024 * 1024:
        with open(path, "rb") as f:
            raw = f.read()
        text = raw.decode("utf-8", errors="replace")
        all_lines = text.splitlines()
        return all_lines[-n:], len(all_lines), True
    # File lon: dem tong so dong bang cach doc xuoi theo khoi (khong
    # load ca file vao bo nho), roi doc nguoc de lay N dong cuoi.
    total = -1
    if size <= TOTAL_COUNT_MAX_BYTES:
        total = 0
        with open(path, "rb") as f:
            while True:
                chunk = f.read(1024 * 1024)
                if not chunk:
                    break
                total += chunk.count(b"\n")
        with open(path, "rb") as f:
            f.seek(size - 1)
            if f.read(1) != b"\n":
                total += 1
    buf = b""
    pos = size
    scanned = 0
    with open(path, "rb") as f:
        while pos > 0 and scanned < TAIL_MAX_SCAN:
            step = min(TAIL_CHUNK, pos)
            pos -= step
            scanned += step
            f.seek(pos)
            buf = f.read(step) + buf
            if buf.count(b"\n") >= n:
                break
    parts = buf.split(b"\n")
    if parts and parts[-1] == b"":
        parts.pop()
    tail = parts[-n:]
    return [p.decode("utf-8", errors="replace") for p in tail], total, True


def server_root(data_dir):
    """Thu muc goc cua Server (cha cua data_dir): chua stop/start/log."""
    return os.path.dirname(os.path.normpath(str(data_dir)))


_SYSTEMD_UNIT_RE = re.compile(r"^[A-Za-z0-9_.@-]+\.service$")


def systemd_unit():
    """Unit systemd quan ly Server (Linux), tu bien moi truong
    MANGO_SERVER_SYSTEMD_UNIT. None neu khong dat / khong hop le.
    Khi co unit, restart/restore PHAI di qua systemctl: neu tu giet
    tien trinh, systemd (Restart=on-failure) se tu bat lai giua chung
    va tranh chap voi worker khoi phuc snapshot."""
    unit = os.environ.get("MANGO_SERVER_SYSTEMD_UNIT", "").strip()
    if unit and _SYSTEMD_UNIT_RE.match(unit):
        return unit
    return None


def render_restart_script(root, port=8443):
    """Noi dung restart_server.ps1 (Windows): cho 3s -> dung Server cu
    -> cho cong ranh (toi da 30s) -> chay start_server.bat.
    Ghi log tung buoc ra restart.log."""
    return (
        "$root = \"" + root + "\"\n"
        "$log = \"$root\\restart.log\"\n"
        "function Log($m){ Add-Content -Path $log -Value (\"$(Get-Date -Format o) $m\") }\n"
        "Log \"=== restart_server.ps1 bat dau ===\"\n"
        "Start-Sleep -Seconds 3\n"
        "Log \"dung server cu (stop_server.ps1)\"\n"
        "& powershell -NoProfile -ExecutionPolicy Bypass -File \"$root\\stop_server.ps1\"\n"
        "$deadline = (Get-Date).AddSeconds(30)\n"
        "while ((Get-Date) -lt $deadline) {\n"
        "    $t = Test-NetConnection -ComputerName 127.0.0.1 -Port "
        + str(int(port)) +
        " -WarningAction SilentlyContinue -InformationLevel Quiet\n"
        "    if (-not $t) { break }\n"
        "    Start-Sleep -Seconds 1\n"
        "}\n"
        "Log \"cong " + str(int(port)) + " da ranh, khoi dong server moi (start_server.bat)\"\n"
        "Start-Process -FilePath \"$root\\start_server.bat\" -WindowStyle Hidden\n"
        "Log \"=== restart_server.ps1 xong ===\"\n"
    )


# Doan python nhung trong restart_server.sh: dung dung tien trinh
# run_server.py co cung data_dir (doc /proc, SIGTERM roi SIGKILL) va
# cho cong ranh. Dung python thay vi pkill/ss vi may Linux toi thieu
# (Debian VM) co the khong co procps/iproute2.
_STOP_PY = """import os, signal, socket, sys, time
data_dir, port = sys.argv[1], int(sys.argv[2])
def pids():
    out = []
    for name in os.listdir('/proc'):
        if not name.isdigit() or int(name) == os.getpid():
            continue
        try:
            raw = open('/proc/' + name + '/cmdline', 'rb').read()
        except OSError:
            continue
        cmd = raw.replace(b'\\x00', b' ').decode('utf-8', 'replace')
        if 'run_server.py' in cmd and data_dir in cmd:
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
deadline = time.time() + 30
while time.time() < deadline:
    s = socket.socket()
    # SO_REUSEADDR nhu uvicorn: khong co thi bind fail suot TIME_WAIT
    # (~30s) du Server cu da chet va cong da dung lai duoc.
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(('127.0.0.1', port)); s.close(); break
    except OSError:
        s.close(); time.sleep(1)
"""


def render_restart_script_sh(root, data_dir, host="127.0.0.1", port=8443,
                             python=None, code_dir=None, unit=None):
    """Noi dung restart_server.sh (Linux): cho 3s -> systemctl restart
    (neu co unit) hoac dung Server cu theo data_dir + cho cong ranh ->
    chay start_server.sh o root (neu co) hoac python run_server.py.
    Ghi log tung buoc ra restart.log, stdout Server vao server.log."""
    python = python or sys.executable or "python3"
    if not code_dir:
        candidate = os.path.join(root, "server")
        if os.path.isfile(os.path.join(candidate, "mangoserver",
                                       "__init__.py")):
            code_dir = candidate
        else:
            code_dir = os.path.dirname(os.path.dirname(
                os.path.abspath(__file__)))
    q = shlex.quote
    lines = [
        "#!/bin/sh",
        "# Mango Server restart (Linux) — sinh boi server_ops.py,",
        "# dung sua tay: file bi ghi de moi lan bam Restart tren dashboard.",
        "ROOT=" + q(str(root)),
        "DATA_DIR=" + q(str(data_dir)),
        "PYTHON=" + q(str(python)),
        'LOG="$ROOT/restart.log"',
        'log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*" >> "$LOG"; }',
        'log "=== restart_server.sh bat dau ==="',
        "sleep 3",
    ]
    if unit:
        lines += [
            'log "systemctl restart ' + unit + '"',
            "systemctl restart " + q(unit) + ' >> "$LOG" 2>&1',
            'log "=== restart_server.sh xong (systemd) ==="',
            "exit 0",
        ]
        return "\n".join(lines) + "\n"
    lines += [
        'log "dung server cu (run_server.py, data_dir=$DATA_DIR)"',
        '"$PYTHON" - "$DATA_DIR" ' + str(int(port)) + " <<'PYEOF'",
        _STOP_PY.rstrip("\n"),
        "PYEOF",
        'log "cong ' + str(int(port)) + ' da ranh, khoi dong server moi"',
        'if [ -x "$ROOT/start_server.sh" ]; then',
        '  nohup "$ROOT/start_server.sh" >> "$ROOT/server.log" 2>&1 &',
        "else",
        "  nohup \"$PYTHON\" " + q(os.path.join(str(code_dir),
                                                  "run_server.py"))
        + " start --data-dir \"$DATA_DIR\" --host " + q(str(host))
        + " --port " + str(int(port))
        + ' >> "$ROOT/server.log" 2>&1 &',
        "fi",
        'log "=== restart_server.sh xong ==="',
    ]
    return "\n".join(lines) + "\n"


def schedule_server_restart(data_dir, host="127.0.0.1", port=8443):
    """Ghi script restart vao thu muc goc Server roi chay detached.
    Tra ngay, khong cho. Tra duong dan script.

    Windows: restart_server.ps1 qua Popen powershell -File (Popen
    thuong, khong DETACHED_PROCESS — da kiem chung tren VM:
    DETACHED_PROCESS lam powershell thoat ma khong chay script).
    Linux: restart_server.sh qua /bin/sh voi start_new_session=True
    de script song sot khi Server bi dung (ke ca khi Server chay duoi
    systemd voi KillMode=process — xem server-setup/linux/)."""
    root = server_root(data_dir)
    if os.name == "nt":
        script = os.path.join(root, "restart_server.ps1")
        with open(script, "w", encoding="utf-8") as f:
            f.write(render_restart_script(root, port=port))
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
               "-File", script]
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                         close_fds=True)
        return script
    script = os.path.join(root, "restart_server.sh")
    content = render_restart_script_sh(
        root, str(data_dir), host=host, port=port, unit=systemd_unit())
    fd = os.open(script, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o755)
    try:
        os.write(fd, content.encode("utf-8"))
    finally:
        os.close(fd)
    try:
        os.chmod(script, 0o755)
    except OSError:
        pass
    subprocess.Popen(["/bin/sh", script], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                     close_fds=True, start_new_session=True)
    return script
