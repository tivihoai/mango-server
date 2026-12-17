"""Tu ap dung goi nang cap client tren Linux (2.3.1).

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
        "LOG=\"$TARGET/logs/updater.log\"",
        "mkdir -p \"$TARGET/logs\" 2>/dev/null || true",
        "exec >>\"$LOG\" 2>&1",
        "echo \"=== updater $(date -Is) staging=$STAGING target=$TARGET pid=$PID ===\"",
        "WAITED=0",
        "while kill -0 \"$PID\" 2>/dev/null; do",
        "  if [ \"$WAITED\" -ge 30 ]; then break; fi",
        "  sleep 1",
        "  WAITED=$((WAITED + 1))",
        "done",
        "# Dung service han truoc khi copy de (client cu da thoat; tranh",
        "# systemd tu restart giua luc copy).",
        f"systemctl --user stop {SYSTEMD_UNIT} >/dev/null 2>&1 || true",
        "BACKUP=\"$TARGET.backup-pre-upgrade\"",
        "rm -rf \"$BACKUP\"",
        "cp -R \"$TARGET\" \"$BACKUP\" || echo \"canh bao: khong backup duoc ban cu\"",
        "if ! cp -R \"$STAGING/.\" \"$TARGET/\"; then",
        "  echo \"LOI copy staging, rollback ban cu\"",
        "  cp -R \"$BACKUP/.\" \"$TARGET/\" || true",
        f"  systemctl --user restart {SYSTEMD_UNIT} >/dev/null 2>&1 || true",
        "  exit 1",
        "fi",
        "find \"$TARGET\" -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true",
        "# Chay lai client: uu tien systemd user service, neu khong thi chay truc tiep.",
        f"if systemctl --user list-unit-files {SYSTEMD_UNIT} >/dev/null 2>&1; then",
        f"  systemctl --user restart {SYSTEMD_UNIT}",
        "  sleep 3",
        f"  if ! systemctl --user is-active --quiet {SYSTEMD_UNIT}; then",
        "    echo \"LOI service khong len sau upgrade, rollback ban cu\"",
        "    cp -R \"$BACKUP/.\" \"$TARGET/\" || true",
        f"    systemctl --user restart {SYSTEMD_UNIT} || true",
        "    exit 1",
        "  fi",
        "elif [ -n \"$RESTART_CMD\" ]; then",
        "  eval \"$RESTART_CMD\" &",
        "else",
        "  python3 \"$TARGET/run_client.py\" --config \"$TARGET/server-client.json\" &",
        "fi",
        "echo \"updater xong OK\"",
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
    # 2.3.1 fix crash loop: client chay duoi systemd user service,
    # thoat code 0 -> systemd (KillMode=control-group mac dinh) giet
    # moi tien trinh con trong cgroup, ke ca updater detached bang
    # start_new_session, TRUOC khi no copy/restart. May offline toi
    # reboot, roi heartbeat_ack gui lai upgrade -> lap vo han.
    # systemd-run --user dua updater sang scope/unit rieng, thoat
    # khoi cgroup cua service. Khong co systemd-run thi fallback cu.
    launched = False
    try:
        unit = f"mango-updater-{pid}"
        proc = subprocess.run(
            ["systemd-run", "--user", "--collect", f"--unit={unit}",
             "/bin/sh", str(script_path)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, timeout=15)
        launched = proc.returncode == 0
    except Exception:
        launched = False
    if not launched:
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
