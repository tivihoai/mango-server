"""Tool cau hinh / tai khoan tren Linux (tuong duong server_tools.py
cua Windows, nhung chi giu nhung gi Linux lam duoc).

- control_login / control_logout / control_status: client Linux LUON
  chay trong session nguoi dung (systemd user service) nen dieu khien
  da bat san — tra giong nhanh "session nguoi dung" cua ban Windows.
- user_list: that, qua `getent passwd` (+ kiem tra admin qua nhom sudo).
- auto_logon_*, user_add, user_remove, user_set_default, switch_user,
  config_set_user_password: STUB — can quyen root / doi mat khau Linux
  (khong lam tu xa qua Mango; dung Settings / lenh tren may).
"""
import getpass
import platform

from . import core
from .errors import MangoError, platform_unsupported

VERSION = "2.2.3"


# ---------- control_* : Linux luon chay trong session nguoi dung ----------

def control_login(config, username=None):
    """Bat dieu khien. Tren Linux client chay bang systemd user service
    nen dieu khien da bat; chi kiem tra username neu dua."""
    current = ""
    try:
        current = getpass.getuser()
    except Exception:
        current = ""
    if username and current and username.strip().lower() != current.strip().lower():
        raise MangoError(
            "WRONG_USER",
            f"Dang dang nhap la '{current}', khong phai '{username}'. "
            f"Dang xuat roi dang nhap bang '{username}'.",
            retryable=False,
        )
    return {
        "control_active": True,
        "already_connected": True,
        "session": {"username": current},
        "message": "Client Linux chay trong session nguoi dung nen dieu khien da bat.",
    }


def control_logout(config):
    """Dung dieu khien — tren Linux khong co agent rieng de dung."""
    return {
        "control_active": True,
        "was_connected": True,
        "message": "Client Linux khong co agent rieng de dung; dieu khien van bat cung client. "
                   "Muon dung han: systemctl --user stop mango-client.service",
    }


def control_status(config):
    """Trang thai dieu khien cua Client Linux."""
    current = ""
    try:
        current = getpass.getuser()
    except Exception:
        current = ""
    return {
        "core_up": True,
        "core_version": VERSION,
        "client_version": VERSION,
        "hostname": platform.node(),
        "console_session": {"username": current},
        "agent_connected": True,
        "agent": {"version": VERSION, "username": current},
        "control_active": True,
    }


# ---------- auto-logon (Linux: chi doc duoc, khong bat/tat tu xa) ----------

def auto_logon_status(config):
    """Xem trang thai auto-logon. Linux (GDM) luu trong
    /etc/gdm3/custom.conf (AutomaticLoginEnable / AutomaticLogin) —
    chi doc duoc neu file ton tai va doc duoc; LightDM/SDDM dung file
    khac (xem ghi chu)."""
    enabled, user = False, ""
    for path in ("/etc/gdm3/custom.conf", "/etc/gdm/custom.conf",
                 "/etc/lightdm/lightdm.conf"):
        try:
            text = open(path, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        in_daemon = False
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("["):
                in_daemon = line.lower() == "[daemon]"
                continue
            if not in_daemon:
                continue
            low = line.lower()
            if low.startswith("automaticloginenable") and "true" in low:
                enabled = True
            elif low.startswith("automaticlogin="):
                user = line.split("=", 1)[1].strip()
            elif low.startswith("autologin-user="):
                user = line.split("=", 1)[1].strip()
                enabled = True
        break
    return {"enabled": enabled, "username": user,
            "note": "Doc tu /etc/gdm3/custom.conf (GDM) hoac "
                    "/etc/lightdm/lightdm.conf (LightDM); bat/tat auto-logon "
                    "can quyen root — lam tay trong Settings -> Users "
                    "(Ubuntu) hoac sua file cau hinh tren may."}


def auto_logon_enable(config, username=None, password=None):
    raise platform_unsupported(
        "Bat auto-logon tu xa chua ho tro tren Linux",
        "Bat auto-logon can ghi /etc/gdm3/custom.conf (can root). "
        "Bat tay: Settings -> Users -> Automatic Login, hoac sua file "
        "tren may (sudo).")


def auto_logon_disable(config):
    raise platform_unsupported(
        "Tat auto-logon tu xa chua ho tro tren Linux",
        "Tat tay: Settings -> Users -> Automatic Login -> Off, hoac "
        "sua /etc/gdm3/custom.conf tren may (sudo).")


# ---------- user (getent) ----------

def user_list(config):
    """Danh sach tai khoan Linux qua `getent passwd` (loc user he thong
    uid < 1000, tru root) + kiem tra admin qua nhom sudo."""
    rc, out, err = core._run(["getent", "passwd"], timeout=15)
    if rc != 0:
        raise MangoError("GETENT_FAILED", "Khong doc duoc danh sach user: "
                         + err.strip()[:200], retryable=False)
    sudo_members = set()
    rc2, out2, _e2 = core._run(["getent", "group", "sudo"], timeout=10)
    if rc2 == 0 and ":" in out2:
        members = out2.strip().split(":")[-1]
        sudo_members = {m.strip() for m in members.split(",") if m.strip()}
    users = []
    for line in out.splitlines():
        parts = line.split(":")
        if len(parts) < 7:
            continue
        name, _pw, uid, _gid, _gecos, _home, shell = parts[:7]
        try:
            uid = int(uid)
        except ValueError:
            continue
        if uid < 1000 and name != "root":
            continue
        if shell.rstrip("/") in ("/usr/sbin/nologin", "/bin/false"):
            continue
        users.append({"username": name,
                      "is_admin": name in sudo_members or name == "root"})
    return {"users": users}


def user_add(config, username, password):
    raise platform_unsupported(
        "Them user tu xa chua ho tro tren Linux",
        "Them user can quyen root + mat khau (useradd). "
        "Lam tay tren may hoac dung run_command (admin) voi useradd.")


def user_remove(config, username=None, index=None):
    raise platform_unsupported(
        "Xoa user tu xa chua ho tro tren Linux",
        "Xoa user can quyen root (userdel). Lam tay "
        "tren may hoac dung run_command (admin).")


def user_set_default(config, username=None, index=None):
    raise platform_unsupported(
        "Dat user mac dinh chua ho tro tren Linux",
        "Client Linux chay theo user dang dang nhap (systemd user "
        "service), khong co khai niem user mac dinh nhu ban Windows.")


def config_set_user_password(config, username=None, password=None, index=None):
    raise platform_unsupported(
        "Doi mat khau user tu xa chua ho tro tren Linux",
        "Mat khau Linux KHONG BAO GIO gui qua Mango. Doi tay tren may: "
        "passwd <username> (can quyen root hoac mat khau cu).")


def switch_user(config, username, confirm_reboot=False):
    raise platform_unsupported(
        "Chuyen user tu xa chua ho tro tren Linux",
        "Linux khong co API chuyen user tu xa. Dung chuyen user o man "
        "hinh khoa / dang xuat roi dang nhap lai.")
