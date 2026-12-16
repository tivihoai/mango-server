"""Thao tac phia Server cho muc "Quan ly Server" (1.2.3).

- validate_registry_data: kiem tra file registry.json khoi phuc.
- tail_log: doc duoi file log hieu qua (khong load ca file neu lon).
- render_restart_script / schedule_server_restart: ghi + chay script
  khoi dong lai Server (Windows, Popen powershell -File).
"""
import os
import re
import subprocess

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


def render_restart_script(root):
    """Noi dung restart_server.ps1: cho 3s -> dung Server cu ->
    cho cong 8443 ranh (toi da 30s) -> chay start_server.bat.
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
        "    $t = Test-NetConnection -ComputerName 127.0.0.1 -Port 8443 -WarningAction SilentlyContinue -InformationLevel Quiet\n"
        "    if (-not $t) { break }\n"
        "    Start-Sleep -Seconds 1\n"
        "}\n"
        "Log \"cong 8443 da ranh, khoi dong server moi (start_server.bat)\"\n"
        "Start-Process -FilePath \"$root\\start_server.bat\" -WindowStyle Hidden\n"
        "Log \"=== restart_server.ps1 xong ===\"\n"
    )


def schedule_server_restart(data_dir):
    """Ghi restart_server.ps1 vao thu muc goc Server roi chay detached
    bang Popen (powershell -File). Tra ngay, khong cho. Tra duong dan script.
    Ghi chu: dung Popen thuong (khong DETACHED_PROCESS, khong Start-Process
    long nhau) — da kiem chung tren VM: DETACHED_PROCESS lam powershell
    thoat ma khong chay script, con Start-Process long trong -Command
    bi hong quoting khi truyen qua Popen. Tien trinh con song sot khi
    Server bi dung vi stop_server.ps1 chi giet dung PID python run_server.py.
    """
    root = server_root(data_dir)
    script = os.path.join(root, "restart_server.ps1")
    with open(script, "w", encoding="utf-8") as f:
        f.write(render_restart_script(root))
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
           "-File", script]
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                     close_fds=True)
    return script
