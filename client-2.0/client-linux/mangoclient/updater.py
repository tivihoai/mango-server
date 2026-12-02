"""Tu ap dung goi nang cap client tren Linux (2.2.2).

Cung nguyen tac nhu ban Windows/macOS (mangoclient/updater.py): tien
trinh client hien tai KHONG tu ghi de code cua chinh no. No chi:
1. Ghi script ap dung (update_apply.sh) vao thu muc tam.
2. Chay script do detached (nen, tach khoi tien trinh client).
3. Thoat ngay de script cho client chet han roi moi copy de.

Script cho tien trinh client cu thoat (vong lap kiem tra PID, timeout
30 giay), copy de staging -> client_dir (cp -R), roi chay lai client:
uu tien khoi dong lai systemd user service `mango-client.service`
(neu service dang duoc enable — cach chay chuan sau khi cai bang
install.sh); neu khong co service thi chay truc tiep lenh khoi dong
lai da cho. Neu requires_restart thi cuoi script chay shutdown -r +1
(can quyen root hoac sudo; neu khong du quyen thi chi ghi log, khong
pha gi).

KHONG chay shutdown that trong test: test chi kiem tra noi dung file
script + mock subprocess.Popen, khong goi apply_update() that tren may
dang chay.
"""
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

WAIT_TIMEOUT_SECONDS = 30
SYSTEMD_UNIT = "mango-client.service"


def _q(path: str) -> str:
    return shlex.quote(str(path))


def render_update_script(staging_dir, client_dir, restart_client_cmd,
                         requires_restart, pid):
    """Sinh noi dung script ap dung (Linux .sh). Tra (ten file, noi dung).

    Tach rieng khoi apply_update() de test duoc noi dung script ma
    khong can chay that.
    """
    staging = str(staging_dir)
    target = str(client_dir)
    cmd = restart_client_cmd or ""
    lines = [
        "#!/bin/sh",
        "# Mango Client updater (Linux) — cho client cu thoat roi copy de + chay lai.",
        f"STAGING={_q(staging)}",
        f"TARGET={_q(target)}",
        f"PID={int(pid)}",
        f"RESTART_CMD={_q(cmd)}",
        "WAITED=0",
        "while kill -0 \"$PID\" 2>/dev/null; do",
        "  if [ \"$WAITED\" -ge 30 ]; then break; fi",
        "  sleep 1",
        "  WAITED=$((WAITED + 1))",
        "done",
        "cp -R \"$STAGING/.\" \"$TARGET/\"",
        "if [ \"$?\" -ne 0 ]; then exit 1; fi",
        "# Chay lai client: uu tien systemd user service, neu khong thi chay truc tiep.",
        f"if systemctl --user list-unit-files {SYSTEMD_UNIT} >/dev/null 2>&1; then",
        f"  systemctl --user restart {SYSTEMD_UNIT}",
        "elif [ -n \"$RESTART_CMD\" ]; then",
        "  eval \"$RESTART_CMD\" &",
        "else",
        "  python3 \"$TARGET/run_client.py\" --config \"$TARGET/server-client.json\" &",
        "fi",
    ]
    if requires_restart:
        lines.append("shutdown -r +1 \"Mango Client da nang cap, khoi dong lai may\"")
    lines.append("exit 0")
    return "update_apply.sh", "\n".join(lines) + "\n"


def apply_update(staging_dir, client_dir, restart_client_cmd,
                 requires_restart):
    """Tao script ap dung, chay detached, tra duong dan script.

    Nguoi goi (agent) thoat ngay sau khi ham nay tra ve de script cho
    tien trinh client chet roi moi copy de.
    """
    pid = os.getpid()
    name, content = render_update_script(
        staging_dir, client_dir, restart_client_cmd, requires_restart, pid)
    script_path = Path(tempfile.gettempdir()) / name
    script_path.write_text(content, encoding="utf-8")
    os.chmod(script_path, 0o755)
    subprocess.Popen(["/bin/sh", str(script_path)],
                     stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL,
                     stdin=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True)
    return str(script_path)


def default_restart_cmd(client_dir, config_path):
    """Lenh chay lai client truc tiep (khi khong co systemd service)."""
    python = sys.executable or "python3"
    return (f"{_q(python)} "
            f"{_q(str(Path(client_dir) / 'run_client.py'))} "
            f"--config {_q(str(config_path))}")
