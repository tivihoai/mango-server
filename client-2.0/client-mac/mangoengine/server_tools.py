"""Tool cau hinh / tai khoan tren macOS (tuong duong server_tools.py
cua Windows, nhung chi giu nhung gi macOS lam duoc).

- control_login / control_logout / control_status: client macOS LUON
  chay trong session nguoi dung (launchd user agent) nen dieu khien
  da bat san — tra giong nhanh "session nguoi dung" cua ban Windows.
- user_list: that, qua `dscl . -list /Users` (+ kiem tra admin qua
  `dsmemberutil` / nhom admin).
- auto_logon_*, user_add, user_remove, user_set_default, switch_user,
  config_set_user_password: STUB — can quyen root / doi mat khau macOS
  (khong lam tu xa qua Mango; dung System Settings tren may).
"""
import getpass
import platform

from . import core
from .errors import MangoError, platform_unsupported

VERSION = "2.2.1"


# ---------- control_* : macOS luon chay trong session nguoi dung ----------

def control_login(config, username=None):
    """Bat dieu khien. Tren macOS client chay bang launchd user agent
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
        "message": "Client macOS chay trong session nguoi dung nen dieu khien da bat.",
    }


def control_logout(config):
    """Dung dieu khien — tren macOS khong co agent rieng de dung."""
    return {
        "control_active": True,
        "was_connected": True,
        "message": "Client macOS khong co agent rieng de dung; dieu khien van bat cung client. "
                   "Muon dung han: launchctl unload ~/Library/LaunchAgents/com.mango.client.plist",
    }


def control_status(config):
    """Trang thai dieu khien cua Client macOS."""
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


# ---------- auto-logon (macOS: khong ho tro tu xa) ----------

def auto_logon_status(config):
    """Xem trang thai auto-logon. macOS khong co API tuong duong
    registry Windows; chi doc duoc qua `defaults` (can quyen doc
    /Library/Preferences)."""
    rc, out, _err = core._run(
        ["defaults", "read", "/Library/Preferences/com.apple.loginwindow",
         "autoLoginUser"], timeout=10)
    user = out.strip() if rc == 0 else ""
    return {"enabled": bool(user), "username": user,
            "note": "Doc tu com.apple.loginwindow autoLoginUser; "
                    "bat/tat auto-logon macOS can lam tay trong "
                    "System Settings -> Users & Groups (can mat khau). "}


def auto_logon_enable(config, username=None, password=None):
    raise platform_unsupported(
        "Bat auto-logon tu xa chua ho tro tren macOS",
        "macOS can ghi kcpassword (can root) + mat khau user — khong "
        "lam tu xa qua Mango. Bat tay: System Settings -> Users & "
        "Groups -> Automatically log in as.")


def auto_logon_disable(config):
    raise platform_unsupported(
        "Tat auto-logon tu xa chua ho tro tren macOS",
        "Tat tay: System Settings -> Users & Groups -> "
        "Automatically log in as -> Off.")


# ---------- user (dscl) ----------

def user_list(config):
    """Danh sach tai khoan macOS qua `dscl . -list /Users`
    (loc user he thong bat dau bang _)."""
    rc, out, err = core._run(["dscl", ".", "-list", "/Users"], timeout=15)
    if rc != 0:
        raise MangoError("DSCL_FAILED", "Khong doc duoc danh sach user: "
                         + err.strip()[:200], retryable=False)
    users = []
    for name in out.split():
        if name.startswith("_"):
            continue
        is_admin = False
        rc2, out2, _e2 = core._run(
            ["dsmemberutil", "checkmembership", "-U", name, "-G", "admin"],
            timeout=10)
        if rc2 == 0 and "is a member" in out2:
            is_admin = True
        users.append({"username": name, "is_admin": is_admin})
    return {"users": users}


def user_add(config, username, password):
    raise platform_unsupported(
        "Them user tu xa chua ho tro tren macOS",
        "Them user can quyen root + mat khau (sysadminctl -addUser). "
        "Lam tay tren may hoac dung run_command (admin) voi sysadminctl.")


def user_remove(config, username=None, index=None):
    raise platform_unsupported(
        "Xoa user tu xa chua ho tro tren macOS",
        "Xoa user can quyen root (sysadminctl -deleteUser). Lam tay "
        "tren may hoac dung run_command (admin).")


def user_set_default(config, username=None, index=None):
    raise platform_unsupported(
        "Dat user mac dinh chua ho tro tren macOS",
        "Client macOS chay theo user dang dang nhap (launchd user "
        "agent), khong co khai niem user mac dinh nhu ban Windows.")


def config_set_user_password(config, username=None, password=None, index=None):
    raise platform_unsupported(
        "Doi mat khau user tu xa chua ho tro tren macOS",
        "Mat khau macOS KHONG BAO GIO gui qua Mango. Doi tay tren may: "
        "System Settings -> Users & Groups.")


def switch_user(config, username, confirm_reboot=False):
    raise platform_unsupported(
        "Chuyen user tu xa chua ho tro tren macOS",
        "macOS khong co API chuyen user tu xa. Dung Fast User Switching "
        "tren may, hoac dang xuat / dang nhap lai.")
