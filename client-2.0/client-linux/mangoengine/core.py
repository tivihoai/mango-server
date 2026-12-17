"""Toan bo logic tool cua Mango Client Linux, doc lap voi tang giao van.

Cung hop dong nhu mangoengine/core.py tren Windows/macOS: moi ham nhan
(config, ...) va tra dict ket qua hoac nem MangoError co cau truc.
ServerLink + Server khong phai doi gi — ten tool, tham so va dang
tra ve giu nguyen het muc co the; chi khac cach lam ben trong
(lenh Linux thay vi Win32/WMI/macOS).

Cach lam tren Linux (khong them dependency, chi dung cong cu Linux
co san + Python chuan):
- Chup man hinh / doc pixel: `gnome-screenshot` / `scrot` / `grim` /
  `import` (ImageMagick) + giai ma PNG bang Python thuan (zlib).
- Chuot / ban phim: `xdotool` (uu tien) hoac `pyautogui` (fallback).
  CAN phien X11 — tren Wayland, xdotool chi dieu khien duoc app
  XWayland; muon dieu khien day du thi dang nhap phien "Ubuntu on Xorg".
- Cua so: `wmctrl` (uu tien) hoac `xdotool`; cay cua so X11: `xwininfo`.
- Clipboard: `wl-copy`/`wl-paste` (Wayland), `xclip` / `xsel` (X11).
- He thong: /proc/cpuinfo, /proc/meminfo, `df`, `ps`, `lspci`.
- OCR (find_text_on_screen / read_window_text): dung `tesseract` NEU
  may da cai (sudo apt install tesseract); chua cai thi bao ro loi
  PLATFORM_UNSUPPORTED thay vi crash.
- Mo app/file: `xdg-open`; thong bao: `notify-send`; do phan giai: `xrandr`.

Tool chi co tren Windows/macOS (registry, WMI, PowerShell, Keychain,
AppleScript, agent-desktop.exe...) duoc stub ro rang: tra loi
PLATFORM_UNSUPPORTED "khong ho tro tren Linux" thay vi crash.
"""

import base64
import json
import os
import platform
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

from .errors import MangoError, invalid_args, permission_denied, platform_unsupported

VERSION = "2.3.1"

STARTED_AT = time.time()

# Shell Tunnel DA GO (2.2.1, giong ban Windows): khong co SSH server
# nao trong client; tunnel_status/tunnel_info ben duoi luon bao "da go".
TUNNEL_CONTROLLER = None

# Linux khong co che do khoa may cua Mango (khoa den man hinh / tam
# ngung input nhu ban Windows) — cac ham _check_lock_* la no-op.
LOCK_CONTROLLER = None

# ----- Phan loai tool: giong het ban Windows (de ServerLink + scope
# khong phai doi). Tool can desktop/input deu chay truc tiep trong
# process tren Linux (khong co session 0 / SYSTEM nhu Windows).
CONTROL_TOOLS = frozenset({
    # Man hinh / capture
    "display_inventory", "list_windows", "screenshot", "screen_preview",
    "get_pixel_color", "find_color_on_screen", "count_color_on_screen",
    "wait_for_pixel", "snapshot", "read_window_text", "find_text_on_screen",
    # Chuot / ban phim / input
    "mouse_move", "mouse_click", "mouse_drag", "mouse_path", "mouse_scroll",
    "keyboard_type", "keyboard_hotkey", "send_keys", "scroll_at",
    "focus_window", "wait_for_window", "input_sequence",
    # Clipboard (theo session)
    "clipboard_get_text", "clipboard_set_text",
    # UI Automation / Win32
    "ui_tree", "ui_find", "ui_click", "ui_set_text", "ui_get_text",
    "find_controls", "click_control", "set_control_text", "get_control_text",
    "click_label", "multi_click",
    # Cua so / hien thi / overlay
    "set_display_resolution", "activate_or_launch", "close_window",
    "set_window_state", "open_path", "set_busy_overlay", "notify_on_screen",
    # Mo ung dung (mo vao session nguoi dung)
    "launch_application",
    # Workflow chay (co the chua buoc dieu khien)
    "run_workflow", "run_saved_workflow",
    # agent-desktop CLI (Windows-only): stub tren Linux
    "desktop_status", "desktop_snapshot", "desktop_find", "desktop_get",
    "desktop_click", "desktop_double_click", "desktop_right_click",
    "desktop_type", "desktop_set_value", "desktop_clear", "desktop_select",
    "desktop_toggle", "desktop_scroll", "desktop_press", "desktop_launch",
    "desktop_list_apps", "desktop_list_windows", "desktop_focus_window",
    "desktop_wait", "desktop_clipboard_get", "desktop_clipboard_set",
    # Assist 2.3.1: background/guide/dry-run/stream/instant/batch
    "assist_status", "assist_mode_set", "assist_stop", "assist_confirm", "background_action", "guide_marker", "dry_run_action", "instant_command", "command_batch", "screen_stream_start", "screen_stream_poll", "screen_stream_stop", "latency_metrics",
})


def is_control_tool(name):
    """True neu tool can desktop/input."""
    return name in CONTROL_TOOLS


def _check_lock_pause():
    return None


def _check_lock_capture():
    return None


def require(config, group):
    if group == "input":
        _check_lock_pause()
    if not config.permission(group):
        raise permission_denied(group)


# ---------- Chay lenh he thong ----------

def _run(argv, timeout=30, input_text=None):
    """Chay 1 lenh, tra (returncode, stdout, stderr). Loi chay / het
    gio -> MangoError (khong de CalledProcessError lo ra ngoai)."""
    try:
        out = subprocess.run(argv, capture_output=True, text=True,
                             errors="replace", encoding="utf-8",
                             input=input_text, timeout=timeout)
    except FileNotFoundError:
        raise MangoError("COMMAND_NOT_FOUND",
                         f"Khong tim thay lenh: {argv[0]}",
                         retryable=False)
    except subprocess.TimeoutExpired:
        raise MangoError("COMMAND_TIMEOUT",
                         f"Lenh chay qua {timeout} giay: {' '.join(argv[:3])}",
                         retryable=True)
    return out.returncode, out.stdout or "", out.stderr or ""




# ---------- Backend chuot / ban phim: xdotool (uu tien) / pyautogui ----------

# Tren Linux khong co API he thong chuan nhu CoreGraphics/Win32 — dung
# cong cu ngoai. `xdotool` la lua chon chinh (nhe, co san trong apt,
# khong can pip). `pyautogui` la fallback khi may da cai san (pip).
# CAN PHIEN X11: tren Wayland, xdotool chi dieu khien duoc cac app
# chay qua XWayland; muon dieu khien day du thi dang nhap phien
# "Ubuntu on Xorg" (chon o man hinh dang nhap). Cac ham duoi day bao
# loi PLATFORM_UNSUPPORTED ro rang khi khong co backend nao.

_INPUT_BACKEND = None  # "xdotool" | "pyautogui" | None
_INPUT_BACKEND_CHECKED = False

# Map ten phim chung -> keysym X11 (xdotool key) / ten pyautogui.
_XDOTOOL_KEYS = {
    "return": "Return", "enter": "Return", "tab": "Tab",
    "space": "space", "escape": "Escape", "esc": "Escape",
    "backspace": "BackSpace", "delete": "Delete",
    "home": "Home", "end": "End", "pageup": "Prior", "pagedown": "Next",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "command": "super", "cmd": "super", "super": "super",
    "option": "Alt", "alt": "Alt", "control": "ctrl", "ctrl": "ctrl",
    "shift": "shift", "capslock": "Caps_Lock",
}
for _i in range(1, 13):
    _XDOTOOL_KEYS[f"f{_i}"] = f"F{_i}"
del _i

_PY_AUTO_GUI_KEYS = {
    "return": "enter", "enter": "enter", "tab": "tab",
    "space": "space", "escape": "esc", "esc": "esc",
    "backspace": "backspace", "delete": "delete",
    "home": "home", "end": "end", "pageup": "pageup",
    "pagedown": "pagedown", "up": "up", "down": "down",
    "left": "left", "right": "right",
    "command": "win", "cmd": "win", "super": "win",
    "option": "alt", "alt": "alt", "control": "ctrl", "ctrl": "ctrl",
    "shift": "shift", "capslock": "capslock",
}
for _i in range(1, 13):
    _PY_AUTO_GUI_KEYS[f"f{_i}"] = f"f{_i}"
del _i

_MODIFIER_NAMES = {"super", "command", "cmd", "alt", "option",
                   "ctrl", "control", "shift"}


def _input_backend():
    """Phat hien backend input: 'xdotool' neu co lenh, neu khong thi
    'pyautogui' neu import duoc, neu khong thi None. Cache ket qua."""
    global _INPUT_BACKEND, _INPUT_BACKEND_CHECKED
    if _INPUT_BACKEND_CHECKED:
        return _INPUT_BACKEND
    _INPUT_BACKEND_CHECKED = True
    if shutil.which("xdotool") is not None:
        _INPUT_BACKEND = "xdotool"
    else:
        try:
            import pyautogui  # noqa: F401
            _INPUT_BACKEND = "pyautogui"
        except Exception:
            _INPUT_BACKEND = None
    return _INPUT_BACKEND


def _require_input_backend():
    backend = _input_backend()
    if backend is None:
        raise platform_unsupported(
            "Dieu khien chuot/ban phim can xdotool hoac pyautogui (chua cai)",
            "Cai bang 'sudo apt install xdotool' hoac "
            "'pip install pyautogui' roi goi lai. Tren Wayland, xdotool "
            "chi lam viec voi app XWayland; dung phien X11 (chon "
            "'Ubuntu on Xorg' luc dang nhap) de dieu khien day du.")
    return backend


def _xdotool_key(name):
    """Map ten phim chung -> keysym xdotool (chu cai/so giu nguyen)."""
    key = (name or "").strip().lower()
    if not key:
        raise invalid_args("ten phim rong")
    if key in _XDOTOOL_KEYS:
        return _XDOTOOL_KEYS[key]
    if len(key) == 1:
        return key
    raise invalid_args(f"phim khong biet: {name!r}")


def _pyautogui_key(name):
    key = (name or "").strip().lower()
    if not key:
        raise invalid_args("ten phim rong")
    if key in _PY_AUTO_GUI_KEYS:
        return _PY_AUTO_GUI_KEYS[key]
    if len(key) == 1:
        return key
    raise invalid_args(f"phim khong biet: {name!r}")


def _mouse_button_number(button):
    b = (button or "left").lower()
    if b == "right":
        return 3
    if b in ("middle", "center"):
        return 2
    return 1


# ---------- PNG thuan Python (doc pixel tu anh chup man hinh) ----------

def _png_size(path):
    """Doc width/height tu header IHDR (khong can PIL)."""
    with open(path, "rb") as fh:
        head = fh.read(33)
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        raise MangoError("BAD_IMAGE", "File khong phai PNG.", retryable=False)
    width, height = struct.unpack(">II", head[16:24])
    return width, height


def _decode_png(path):
    """Giai ma PNG 8/16-bit (colortype 0/2/3/4/6) -> (w, h, bytes RGBA).
    Dung cho get_pixel_color / find_color / count_color. Cong cu chup
    tren Linux thuong ra PNG RGBA 8-bit nen duong nay la du."""
    raw = Path(path).read_bytes()
    if raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise MangoError("BAD_IMAGE", "File khong phai PNG.", retryable=False)
    pos, width, height, bitdepth, colortype = 8, 0, 0, 0, 0
    palette, idat, trns = None, bytearray(), None
    while pos < len(raw):
        length = struct.unpack(">I", raw[pos:pos + 4])[0]
        ctype = raw[pos + 4:pos + 8]
        data = raw[pos + 8:pos + 8 + length]
        if ctype == b"IHDR":
            width, height, bitdepth, colortype = struct.unpack(">IIBB", data[:10])
        elif ctype == b"PLTE":
            palette = data
        elif ctype == b"tRNS":
            trns = data
        elif ctype == b"IDAT":
            idat += data
        elif ctype == b"IEND":
            break
        pos += 12 + length
    if bitdepth not in (8, 16):
        raise MangoError("BAD_IMAGE", f"PNG bit depth {bitdepth} khong ho tro (can 8/16).",
                         retryable=False)
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(colortype)
    if channels is None:
        raise MangoError("BAD_IMAGE", f"PNG color type {colortype} khong ho tro.",
                         retryable=False)
    try:
        inflated = zlib.decompress(bytes(idat))
    except zlib.error as exc:
        raise MangoError("BAD_IMAGE", f"Giai nen PNG that bai: {exc}", retryable=False)
    bytes_per_sample = 2 if bitdepth == 16 else 1
    stride = width * channels * bytes_per_sample
    out = bytearray(width * height * 4)
    prev = bytearray(stride)
    p = 0
    for y in range(height):
        ftype = inflated[p]
        p += 1
        line = bytearray(inflated[p:p + stride])
        p += stride
        bpp = channels * bytes_per_sample
        if ftype == 1:  # Sub
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                pp = a + b - c
                pa, pb, pc = abs(pp - a), abs(pp - b), abs(pp - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 0xFF
        elif ftype != 0:
            raise MangoError("BAD_IMAGE", f"Bo loc PNG {ftype} khong ho tro.",
                             retryable=False)
        prev = line
        for x in range(width):
            base = (y * width + x) * 4
            off = x * channels * bytes_per_sample
            if bitdepth == 16:
                vals = [line[off + c * 2] for c in range(channels)]
            else:
                vals = [line[off + c] for c in range(channels)]
            if colortype == 2:
                r, g, b, a = vals[0], vals[1], vals[2], 255
            elif colortype == 6:
                r, g, b, a = vals
            elif colortype == 0:
                r = g = b = vals[0]
                a = 255
            elif colortype == 4:
                r = g = b = vals[0]
                a = vals[1]
            else:  # palette
                idx = vals[0]
                r = palette[idx * 3]
                g = palette[idx * 3 + 1]
                b = palette[idx * 3 + 2]
                a = trns[idx] if trns and idx < len(trns) else 255
            out[base:base + 4] = bytes((r, g, b, a))
    return width, height, bytes(out)


def _encode_png_rgba(width, height, rgba):
    """Ma hoa lai RGBA -> PNG (filter 0, khong nen anh phu). Dung cho
    screen_preview (crop) khi khong co PIL."""
    def chunk(ctype, data):
        out = struct.pack(">I", len(data)) + ctype + data
        out += struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)
        return out
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)
        raw += rgba[y * stride:(y + 1) * stride]
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))


def _screenshot_png(timeout=30):
    """Chup man hinh chinh, tra duong dan file PNG tam (nguoi goi tu xoa).

    Thu lan luot cac cong cu Linux: gnome-screenshot (GNOME/X11),
    scrot, grim (Wayland/wlroots), import (ImageMagick). Cong cu nao
    chay duoc va cho ra file PNG khac rong thi dung. Khong co cong cu
    nao -> MangoError SCREENSHOT_FAILED kem huong dan cai dat.
    Luu y: gnome-screenshot tren Wayland khong chup duoc toan man hinh
    (can portal); tren Wayland dung grim (sudo apt install grim)."""
    fd, path = tempfile.mkstemp(suffix=".png", prefix="mango-shot-")
    os.close(fd)
    attempts = []
    if shutil.which("gnome-screenshot") is not None:
        attempts.append(["gnome-screenshot", "-f", path])
    if shutil.which("scrot") is not None:
        attempts.append(["scrot", path])
    if shutil.which("grim") is not None:
        attempts.append(["grim", path])
    if shutil.which("import") is not None:
        attempts.append(["import", "-window", "root", path])
    if not attempts:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise MangoError(
            "SCREENSHOT_FAILED",
            "Khong co cong cu chup man hinh tren may Linux nay. Cai 1 "
            "trong cac cong cu: 'sudo apt install gnome-screenshot' "
            "(GNOME/X11), 'sudo apt install scrot', 'sudo apt install "
            "grim' (Wayland), hoac 'sudo apt install imagemagick'.",
            retryable=False)
    last_err = ""
    for argv in attempts:
        try:
            rc, _out, err = _run(argv, timeout=timeout)
        except MangoError:
            continue
        if rc == 0 and os.path.exists(path) and os.path.getsize(path) > 0:
            return path
        last_err = (err or "").strip()[:200]
        try:
            os.unlink(path)
        except OSError:
            pass
        fd, path = tempfile.mkstemp(suffix=".png", prefix="mango-shot-")
        os.close(fd)
    try:
        os.unlink(path)
    except OSError:
        pass
    raise MangoError(
        "SCREENSHOT_FAILED",
        "Chup man hinh that bai (da thu gnome-screenshot/scrot/grim/"
        "import). " + last_err,
        retryable=False)



def _image_result_png(path, label):
    width, height = _png_size(path)
    data = Path(path).read_bytes()
    return {"label": label, "mime_type": "image/png",
            "base64": base64.b64encode(data).decode(),
            "width": width, "height": height}

# ---------- Chi doc ----------

def mango_status(config):
    return {
        "name": "MangoMCP",
        "version": VERSION,
        "hostname": platform.node(),
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "uptime_seconds": round(time.time() - STARTED_AT, 1),
        "permissions": config.data.get("permissions", {}),
        "clients": [],
        "overlay": {"active": False},
        "lock": lock_status(config),
        "master_password_set": False,
        "master_token_retired": False,
        "tunnel": tunnel_status(config),
    }


def tunnel_status(config):
    """Trang thai Shell Tunnel — DA GO khoi Client 2.x (2.2.1, giong
    ban Windows). Khong con cach nao bat tunnel len nua."""
    return {"enabled": False, "running": False, "removed": True,
            "host": "127.0.0.1", "port": 8768, "shell": "",
            "host_key_fingerprint": "", "connections": 0, "started_at": 0,
            "paused_blocked": False, "error": "",
            "note": "Shell Tunnel da go khoi Client 2.x (2.2.1) vi vuot "
                    "qua scopes/allowlist va khong co gioi han dang nhap sai."}


def tunnel_info(config):
    """Thong bao Shell Tunnel da go (2.2.1)."""
    return {
        **tunnel_status(config),
        "what": "Shell Tunnel (SSH server rieng, vuot qua scopes/allowlist) "
                "da go khoi Client 2.x tu 2.2.1. Khong con cach nao mo SSH "
                "vao may qua Mango nua; dung SSH rieng cua may neu can.",
    }


def lock_status(config):
    """Trang thai che do khoa may. Linux khong co LockController cua
    Mango: luon bao theo config (mac dinh tat)."""
    lock_cfg = config.data.get("lock", {}) or {}
    return {"enabled": bool(lock_cfg.get("enabled", False)), "state": "off",
            "password_set": bool(lock_cfg.get("password_sha256")),
            "pause_minutes": lock_cfg.get("pause_minutes", 15),
            "screen_mode": lock_cfg.get("screen_mode", "visible"),
            "agent_input_blocked": False, "agent_capture_blocked": False,
            "note": "Linux khong co che do khoa may cua Mango (chi doc trang thai). "
                    "Khoa man hinh Linux: loginctl lock-session."}



def system_info(config):
    """Thong tin may Linux: /proc/cpuinfo + /proc/meminfo + df + ps +
    lspci (GPU) + /etc/os-release (ten distro). Tat ca best-effort."""
    cpu_model, cpu_cores, cpu_logical = "", 0, 0
    try:
        cpuinfo = Path("/proc/cpuinfo").read_text(encoding="utf-8",
                                                  errors="replace")
        physical = set()
        for line in cpuinfo.splitlines():
            if line.startswith("model name"):
                cpu_model = line.split(":", 1)[1].strip()
            elif line.startswith("processor"):
                cpu_logical += 1
            elif line.startswith("core id"):
                physical.add(line.split(":", 1)[1].strip())
            elif line.startswith("cpu cores"):
                try:
                    cpu_cores = int(line.split(":", 1)[1].strip())
                except ValueError:
                    pass
        if not cpu_cores:
            cpu_cores = len(physical) or cpu_logical or os.cpu_count() or 0
        if not cpu_logical:
            cpu_logical = os.cpu_count() or 0
    except OSError:
        cpu_logical = os.cpu_count() or 0
        cpu_cores = cpu_logical
    if not cpu_model:
        cpu_model = platform.processor() or ""
    # RAM: /proc/meminfo (kB).
    mem_total_gb, mem_used_gb, mem_detail = 0.0, 0.0, []
    try:
        meminfo = {}
        for line in Path("/proc/meminfo").read_text(
                encoding="utf-8", errors="replace").splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meminfo[k.strip()] = v.strip().split()[0]
        total_kb = int(meminfo.get("MemTotal", 0) or 0)
        avail_kb = int(meminfo.get("MemAvailable", 0) or 0)
        mem_total_gb = round(total_kb / (1024 * 1024), 2)
        mem_used_gb = round((total_kb - avail_kb) / (1024 * 1024), 2)
        mem_detail = [
            {"label": "total", "size_gb": mem_total_gb},
            {"label": "used", "size_gb": mem_used_gb},
            {"label": "free", "size_gb": round(avail_kb / (1024 * 1024), 2)},
        ]
    except (OSError, ValueError):
        pass
    # CPU % uoc luong: tong %CPU cua moi tien trinh / so core logic.
    cpu_percent = 0.0
    try:
        rc, out, _err = _run(["ps", "-A", "-o", "%cpu="], timeout=15)
        if rc == 0:
            total = sum(float(x) for x in out.split() if x)
            cpu_percent = round(min(100.0, total / max(1, cpu_logical)), 1)
    except (MangoError, ValueError):
        pass
    # GPU: lspci (VGA / 3D / Display).
    gpu = []
    try:
        rc, out, _err = _run(["lspci"], timeout=15)
        if rc == 0:
            for line in out.splitlines():
                if re.search(r"VGA|3D controller|Display", line, re.I):
                    gpu.append({"name": line.split(":", 2)[-1].strip()
                                if line.count(":") >= 2 else line.strip(),
                                "vendor": ""})
    except MangoError:
        pass
    # Dia: df -k (chi filesystem local).
    disks = []
    try:
        rc, out, _err = _run(["df", "-k", "-l"], timeout=10)
        if rc == 0:
            for line in out.splitlines()[1:]:
                parts = line.split()
                if len(parts) >= 6:
                    try:
                        total_kb, used_kb = int(parts[1]), int(parts[2])
                    except ValueError:
                        continue
                    disks.append({
                        "device": parts[0], "mount": " ".join(parts[5:]),
                        "total_gb": round(total_kb / (1024 * 1024), 2),
                        "used_gb": round(used_kb / (1024 * 1024), 2),
                        "free_gb": round((total_kb - used_kb) / (1024 * 1024), 2),
                    })
    except MangoError:
        pass
    # Distro + uptime.
    distro = ""
    try:
        for line in Path("/etc/os-release").read_text(
                encoding="utf-8", errors="replace").splitlines():
            if line.startswith("PRETTY_NAME="):
                distro = line.split("=", 1)[1].strip().strip('"')
                break
    except OSError:
        pass
    uptime_seconds = 0.0
    try:
        uptime_seconds = float(Path("/proc/uptime").read_text(
            encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        pass
    return {
        "os": platform.platform(),
        "distro": distro,
        "hostname": platform.node(),
        "user": os.environ.get("USER", ""),
        "cpu_logical": cpu_logical,
        "cpu_model": cpu_model,
        "cpu_cores": cpu_cores,
        "cpu_ghz": None,
        "cpu_percent": cpu_percent,
        "memory_used_gb": mem_used_gb,
        "memory_detail": mem_detail,
        "gpu": gpu,
        "gpu_note": "" if gpu else "Khong doc duoc GPU (can lspci).",
        "disks": disks,
        "uptime_seconds": round(uptime_seconds, 1),
    }



def list_processes(config, name_filter: str = None, limit: int = 50):
    """Liet ke tien trinh dang chay (ten, PID, bo nho) qua `ps`."""
    require(config, "input")
    rc, out, err = _run(["ps", "-ax", "-o",
                         "pid=,ppid=,user=,%cpu=,%mem=,rss=,command="],
                        timeout=15)
    if rc != 0:
        raise MangoError("PS_FAILED", "Lenh ps that bai: " + err.strip()[:200],
                         retryable=False)
    rows = []
    for line in out.splitlines():
        parts = line.split(None, 6)
        if len(parts) < 7:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
            cpu, mem, rss = float(parts[3]), float(parts[4]), int(parts[5])
        except ValueError:
            continue
        command = parts[6]
        name = os.path.basename(command.split()[0]) if command.split() else ""
        if name_filter and name_filter.lower() not in (name + " " + command).lower():
            continue
        rows.append({"pid": pid, "ppid": ppid, "user": parts[2],
                     "cpu_percent": cpu, "mem_percent": mem,
                     "rss_kb": rss, "name": name, "command": command[:300]})
        if len(rows) >= limit:
            break
    return {"processes": rows, "count": len(rows)}


def display_inventory(config):
    """Danh sach man hinh qua `xrandr --query` (X11). Khong co xrandr
    thi fallback: kich thuoc man hinh chinh tu anh chup."""
    require(config, "input")
    displays = []
    if shutil.which("xrandr") is not None:
        try:
            rc, out, _err = _run(["xrandr", "--query"], timeout=10)
        except MangoError:
            rc, out = 1, ""
        if rc == 0:
            for line in out.splitlines():
                m = re.match(
                    r"^(\S+) connected (?:primary )?(\d+)x(\d+)\+(\d+)\+(\d+)",
                    line)
                if m:
                    displays.append({
                        "name": m.group(1),
                        "model": "",
                        "resolution": f"{m.group(2)} x {m.group(3)}",
                        "main": "primary" in line,
                        "vendor": "",
                        "x": int(m.group(4)), "y": int(m.group(5)),
                    })
    if not displays:
        # Fallback: kich thuoc man hinh chinh tu anh chup.
        try:
            path = _screenshot_png()
            try:
                w, h = _png_size(path)
                displays.append({"name": "Main Display", "model": "",
                                 "resolution": f"{w} x {h}", "main": True,
                                 "vendor": ""})
            finally:
                os.unlink(path)
        except MangoError:
            pass
    return {"displays": displays}



def list_windows(config):
    """Liet ke cua so dang mo qua `wmctrl -lG` (uu tien) hoac
    `xdotool search` (X11). Tra {"windows": [{title, app, x, y,
    width, height}]}. Tren Wayland khong co wmctrl/xdotool thi tra
    list rong kem ghi chu."""
    require(config, "input")
    wins = _list_windows_all()
    out = [{"app": w.get("app", ""), "title": w.get("title", ""),
            "x": w["x"], "y": w["y"], "width": w["width"],
            "height": w["height"]} for w in wins]
    return {"windows": out}



def screenshot(config):
    """Chup man hinh chinh (PNG base64). Can 1 cong cu chup man hinh
    (gnome-screenshot/scrot/grim/import) — xem _screenshot_png."""
    _check_lock_capture()
    require(config, "input")
    path = _screenshot_png()
    try:
        return _image_result_png(path, "screenshot")
    finally:
        os.unlink(path)


def screen_preview(config, region: list = None, scale: float = 0.5, jpeg_quality: int = 58):
    """Chup man hinh roi thu nho / cat vung (PNG base64).

    Khac ban Windows: tra PNG thay vi JPEG (khong co PIL tren Linux
    chuan); region cat chinh xac bang pixel.
    scale lam tron kich thuoc. jpeg_quality khong dung tren Linux."""
    _check_lock_capture()
    require(config, "input")
    path = _screenshot_png()
    try:
        width, height, rgba = _decode_png(path)
        x0, y0, w, h = 0, 0, width, height
        if region:
            try:
                rx, ry, rw, rh = (int(v) for v in region)
                x0 = max(0, rx)
                y0 = max(0, ry)
                w = max(1, min(rw, width - x0))
                h = max(1, min(rh, height - y0))
            except (ValueError, TypeError):
                raise invalid_args("region phai la [x, y, width, height]")
        if scale and scale != 1.0:
            nw = max(1, int(w * scale))
            nh = max(1, int(h * scale))
        else:
            nw, nh = w, h
        # Lay mau gan nhat (nearest neighbour) — du cho preview.
        cropped = bytearray(nw * nh * 4)
        for dy in range(nh):
            sy = y0 + min(h - 1, int(dy * h / nh))
            for dx in range(nw):
                sx = x0 + min(w - 1, int(dx * w / nw))
                s = (sy * width + sx) * 4
                d = (dy * nw + dx) * 4
                cropped[d:d + 4] = rgba[s:s + 4]
        data = _encode_png_rgba(nw, nh, bytes(cropped))
        return {"mime_type": "image/png",
                "base64": base64.b64encode(data).decode(),
                "width": nw, "height": nh}
    finally:
        os.unlink(path)


def _pixel_at(x, y):
    """Chup man hinh roi doc pixel (x, y). Tra (width, height, rgb)."""
    path = _screenshot_png()
    try:
        width, height, rgba = _decode_png(path)
        if not (0 <= x < width and 0 <= y < height):
            raise invalid_args(
                f"diem ({x},{y}) nam ngoai man hinh {width}x{height}")
        off = (y * width + x) * 4
        return width, height, list(rgba[off:off + 3])
    finally:
        os.unlink(path)


def get_pixel_color(config, x: int, y: int):
    """Doc mau tai 1 diem (vong phan hoi kin cua bot)."""
    _check_lock_capture()
    require(config, "input")
    _w, _h, rgb = _pixel_at(int(x), int(y))
    return {"x": int(x), "y": int(y), "rgb": rgb}


def _match(rgb, target, tolerance):
    return all(abs(int(a) - int(b)) <= tolerance for a, b in zip(rgb[:3], target[:3]))


def _find_color(rgb_target, region=None, tolerance=0, want_count=False):
    path = _screenshot_png()
    try:
        width, height, rgba = _decode_png(path)
        x0, y0, w, h = 0, 0, width, height
        if region:
            rx, ry, rw, rh = (int(v) for v in region)
            x0, y0 = max(0, rx), max(0, ry)
            w = max(0, min(rw, width - x0))
            h = max(0, min(rh, height - y0))
        found, count = None, 0
        for yy in range(y0, y0 + h):
            base = yy * width * 4
            for xx in range(x0, x0 + w):
                off = base + xx * 4
                if _match(rgba[off:off + 3], rgb_target, tolerance):
                    count += 1
                    if found is None:
                        found = {"x": xx, "y": yy,
                                 "rgb": list(rgba[off:off + 3])}
                    if not want_count:
                        return {"found": True, **found,
                                "screen_width": width, "screen_height": height}
        if want_count:
            return {"count": count, "screen_width": width,
                    "screen_height": height}
        return {"found": False, "screen_width": width,
                "screen_height": height}
    finally:
        os.unlink(path)


def find_color_on_screen(config, rgb: list, region: list = None,
                         tolerance: int = 0):
    """Tim diem dau tien co mau rgb (quy ve vung region neu co)."""
    _check_lock_capture()
    require(config, "input")
    if len(rgb or []) < 3:
        raise invalid_args("rgb phai co 3 gia tri [r, g, b]")
    return _find_color(list(rgb)[:3], region, tolerance)


def count_color_on_screen(config, rgb: list, region: list = None, tolerance: int = 0):
    """Dem so pixel co mau rgb (quy ve vung region neu co)."""
    _check_lock_capture()
    require(config, "input")
    if len(rgb or []) < 3:
        raise invalid_args("rgb phai co 3 gia tri [r, g, b]")
    return _find_color(list(rgb)[:3], region, tolerance, want_count=True)


def wait_for_pixel(config, x: int, y: int, rgb: list, timeout_seconds: float = 10.0,
                   tolerance: int = 0, interval_seconds: float = 0.5):
    """Doi den khi pixel (x, y) doi sang mau rgb (poll)."""
    _check_lock_capture()
    require(config, "input")
    if len(rgb or []) < 3:
        raise invalid_args("rgb phai co 3 gia tri [r, g, b]")
    target = list(rgb)[:3]
    deadline = time.time() + float(timeout_seconds)
    last = None
    while True:
        _w, _h, cur = _pixel_at(int(x), int(y))
        last = cur
        if _match(cur, target, tolerance):
            return {"found": True, "x": int(x), "y": int(y), "rgb": cur}
        if time.time() >= deadline:
            return {"found": False, "x": int(x), "y": int(y),
                    "rgb": last,
                    "expected": target}
        time.sleep(max(0.1, float(interval_seconds)))


def snapshot(config, annotate: bool = True, window_title: str = None, max_width: int = 1280):
    """Chup man hinh (co thu nho ve max_width bang giai ma PNG thuan
    Python — khong can PIL/ImageMagick).

    Khac ban Windows: khong ve chu thich len anh (annotate bi bo qua,
    khong co PIL); window_title cung chi de tuong thich — Linux luon
    chup toan man hinh chinh."""
    _check_lock_capture()
    require(config, "input")
    path = _screenshot_png()
    try:
        width, height, rgba = _decode_png(path)
        if max_width and width > int(max_width):
            nw = int(max_width)
            nh = max(1, int(height * nw / width))
            small = bytearray(nw * nh * 4)
            for dy in range(nh):
                sy = min(height - 1, int(dy * height / nh))
                for dx in range(nw):
                    sx = min(width - 1, int(dx * width / nw))
                    s = (sy * width + sx) * 4
                    d = (dy * nw + dx) * 4
                    small[d:d + 4] = rgba[s:s + 4]
            data = _encode_png_rgba(nw, nh, bytes(small))
            return {"label": "snapshot", "mime_type": "image/png",
                    "base64": base64.b64encode(data).decode(),
                    "width": nw, "height": nh}
        return _image_result_png(path, "snapshot")
    finally:
        os.unlink(path)



# ---------- Chuot / ban phim (xdotool / pyautogui) ----------


def mouse_move(config, x: int, y: int):
    require(config, "input")
    backend = _require_input_backend()
    if backend == "xdotool":
        rc, _o, err = _run(["xdotool", "mousemove", str(int(x)), str(int(y))],
                           timeout=15)
        if rc != 0:
            raise MangoError("MOUSE_FAILED", "xdotool mousemove that bai: "
                             + err.strip()[:200], retryable=False)
    else:
        import pyautogui
        pyautogui.moveTo(int(x), int(y))
    return {"ok": True, "x": int(x), "y": int(y)}



def mouse_click(config, x: int = None, y: int = None, button: str = "left", clicks: int = 1):
    require(config, "input")
    backend = _require_input_backend()
    n = max(1, int(clicks))
    if backend == "xdotool":
        if x is not None and y is not None:
            rc, _o, err = _run(["xdotool", "mousemove", str(int(x)), str(int(y))],
                               timeout=15)
            if rc != 0:
                raise MangoError("MOUSE_FAILED", "xdotool mousemove that bai: "
                                 + err.strip()[:200], retryable=False)
        rc, _o, err = _run(["xdotool", "click", "--repeat", str(n),
                            "--delay", "50",
                            str(_mouse_button_number(button))], timeout=15)
        if rc != 0:
            raise MangoError("MOUSE_FAILED", "xdotool click that bai: "
                             + err.strip()[:200], retryable=False)
    else:
        import pyautogui
        pyautogui.click(x=int(x) if x is not None else None,
                        y=int(y) if y is not None else None,
                        clicks=n, button=(button or "left").lower())
    return {"ok": True, "x": x, "y": y, "button": button, "clicks": n}



def mouse_drag(config, from_x: int, from_y: int, to_x: int, to_y: int, duration_seconds: float = 0.5, button: str = "left"):
    require(config, "input")
    backend = _require_input_backend()
    if backend == "xdotool":
        btn = str(_mouse_button_number(button))
        for argv in (["xdotool", "mousemove", str(int(from_x)), str(int(from_y))],
                     ["xdotool", "mousedown", btn]):
            rc, _o, err = _run(argv, timeout=15)
            if rc != 0:
                raise MangoError("MOUSE_FAILED", "xdotool that bai: "
                                 + err.strip()[:200], retryable=False)
        steps = max(2, int(float(duration_seconds) / 0.02))
        for i in range(1, steps + 1):
            x = int(from_x) + (int(to_x) - int(from_x)) * i // steps
            y = int(from_y) + (int(to_y) - int(from_y)) * i // steps
            _run(["xdotool", "mousemove", str(x), str(y)], timeout=15)
            time.sleep(float(duration_seconds) / steps)
        rc, _o, err = _run(["xdotool", "mouseup", btn], timeout=15)
        if rc != 0:
            raise MangoError("MOUSE_FAILED", "xdotool mouseup that bai: "
                             + err.strip()[:200], retryable=False)
    else:
        import pyautogui
        pyautogui.moveTo(int(from_x), int(from_y))
        pyautogui.dragTo(int(to_x), int(to_y),
                         duration=float(duration_seconds),
                         button=(button or "left").lower())
    return {"ok": True}



def mouse_path(config, points: list, total_duration_seconds: float = 1.0, button: str = "left"):
    """Di chuot qua cac diem. button="left" (mac dinh, giong Windows)
    thi giu nut trai trong luc di; button="none" thi chi di khong."""
    require(config, "input")
    if not points or len(points) < 2:
        raise invalid_args("points phai co it nhat 2 diem [x, y]")
    hold = (button or "left").lower() != "none"
    backend = _require_input_backend()
    total = max(0.05, float(total_duration_seconds))
    per = total / (len(points) - 1)
    if backend == "xdotool":
        btn = str(_mouse_button_number(button)) if hold else "1"
        start = points[0]
        _run(["xdotool", "mousemove", str(int(start[0])), str(int(start[1]))],
             timeout=15)
        if hold:
            _run(["xdotool", "mousedown", btn], timeout=15)
        for pt in points[1:]:
            _run(["xdotool", "mousemove", str(int(pt[0])), str(int(pt[1]))],
                 timeout=15)
            time.sleep(per)
        if hold:
            _run(["xdotool", "mouseup", btn], timeout=15)
    else:
        import pyautogui
        start = points[0]
        pyautogui.moveTo(int(start[0]), int(start[1]))
        if hold:
            pyautogui.mouseDown(button=(button or "left").lower())
        for pt in points[1:]:
            pyautogui.moveTo(int(pt[0]), int(pt[1]), duration=per)
        if hold:
            pyautogui.mouseUp(button=(button or "left").lower())
    return {"ok": True, "points": len(points)}



def mouse_scroll(config, clicks: int):
    """Cuon chuot: clicks > 0 cuon len, < 0 cuon xuong (xdotool: nut 4
    len, nut 5 xuong)."""
    require(config, "input")
    backend = _require_input_backend()
    n = int(clicks)
    if backend == "xdotool":
        btn = "4" if n >= 0 else "5"
        rc, _o, err = _run(["xdotool", "click", "--repeat", str(abs(n)),
                            btn], timeout=15)
        if rc != 0:
            raise MangoError("MOUSE_FAILED", "xdotool scroll that bai: "
                             + err.strip()[:200], retryable=False)
    else:
        import pyautogui
        pyautogui.scroll(n * 120)
    return {"ok": True, "clicks": n}



def keyboard_type(config, text: str, interval_seconds: float = 0.005):
    """Go chuoi ky tu (Unicode). xdotool type go duoc ca tieng Viet
    (can dung layout ban phim); ky tu dac biet \n -> Return."""
    require(config, "input")
    backend = _require_input_backend()
    text = str(text)
    if backend == "xdotool":
        delay_ms = max(0, int(float(interval_seconds or 0) * 1000))
        rc, _o, err = _run(["xdotool", "type", "--delay", str(delay_ms),
                            "--", text], timeout=60)
        if rc != 0:
            raise MangoError("KEYBOARD_FAILED", "xdotool type that bai: "
                             + err.strip()[:200], retryable=False)
    else:
        import pyautogui
        pyautogui.typewrite(text, interval=float(interval_seconds or 0))
    return {"ok": True, "chars": len(text)}



def keyboard_hotkey(config, keys: list):
    """Nhan to hop phim: ["ctrl", "s"], ["super", "l"], ["alt", "f4"].
    Ten phim: super (phim Windows/Super), alt, ctrl, shift + phim
    thuong (a-z, 0-9, return, tab, space, escape, mui ten, f1-f12...).
    Luu y Linux: "super" la phim Super/Windows, "ctrl" la Control."""
    require(config, "input")
    parts = [str(k).strip().lower() for k in (keys or []) if str(k).strip()]
    if not parts:
        raise invalid_args("keys rong, vi du: ['ctrl', 's']")
    for p in parts[:-1]:
        if p not in _MODIFIER_NAMES:
            raise invalid_args(f"modifier khong biet: {p!r}")
    backend = _require_input_backend()
    if backend == "xdotool":
        combo = "+".join(_xdotool_key(p) for p in parts)
        rc, _o, err = _run(["xdotool", "key", "--clearmodifiers", combo],
                           timeout=15)
        if rc != 0:
            raise MangoError("KEYBOARD_FAILED", "xdotool key that bai: "
                             + err.strip()[:200], retryable=False)
    else:
        import pyautogui
        pyautogui.hotkey(*[_pyautogui_key(p) for p in parts])
    return {"ok": True, "keys": parts}



def send_keys(config, keys: str):
    """Gui to hop phim dang chu: "ctrl+s", "super+l", "enter".
    Giong ban Windows (tach bang "+"), chi khac: tren Linux "super"
    la phim Super/Windows, "ctrl" la phim Control."""
    require(config, "input")
    parts = [p.strip().lower() for p in str(keys).split("+") if p.strip()]
    if not parts:
        raise invalid_args("keys rong, vi du hop le: 'ctrl+s'")
    keyboard_hotkey(config, parts)
    return {"ok": True, "keys": parts}



def scroll_at(config, x: int, y: int, clicks: int):
    require(config, "input")
    mouse_move(config, int(x), int(y))
    mouse_scroll(config, int(clicks))
    return {"ok": True}



# ---------- Cua so (wmctrl / xdotool) ----------

def _wmctrl_list():
    """Tra list dict cua so tu `wmctrl -lG` (id hex, desktop, x, y, w,
    h, host, title). Khong co wmctrl / loi -> list rong."""
    if shutil.which("wmctrl") is None:
        return []
    try:
        rc, out, _err = _run(["wmctrl", "-lG"], timeout=15)
    except MangoError:
        return []
    if rc != 0:
        return []
    windows = []
    for line in out.splitlines():
        parts = line.split(None, 7)
        if len(parts) < 8:
            continue
        try:
            x, y, w, h = (int(v) for v in parts[2:6])
        except ValueError:
            continue
        windows.append({"id": parts[0], "app": parts[6],
                        "title": parts[7], "x": x, "y": y,
                        "width": w, "height": h})
    return windows


def _xdotool_list():
    """Tra list dict cua so tu `xdotool search` + getwindowname /
    getwindowgeometry (X11). Khong co xdotool / loi -> list rong."""
    if shutil.which("xdotool") is None:
        return []
    try:
        rc, out, _err = _run(["xdotool", "search", "--onlyvisible",
                              "--name", ".*"], timeout=15)
    except MangoError:
        return []
    if rc != 0:
        return []
    windows = []
    for wid in [ln.strip() for ln in out.splitlines()
                if ln.strip().isdigit()][:100]:
        try:
            _rc, name, _e = _run(["xdotool", "getwindowname", wid],
                                 timeout=10)
            _rc, geom, _e = _run(["xdotool", "getwindowgeometry", wid],
                                 timeout=10)
        except MangoError:
            continue
        m_pos = re.search(r"Position:\s*(\d+),(\d+)", geom)
        m_geo = re.search(r"Geometry:\s*(\d+)x(\d+)", geom)
        x, y = (int(m_pos.group(1)), int(m_pos.group(2))) if m_pos else (0, 0)
        w, h = (int(m_geo.group(1)), int(m_geo.group(2))) if m_geo else (0, 0)
        windows.append({"id": wid, "app": "", "title": name.strip(),
                        "x": x, "y": y, "width": w, "height": h})
    return windows


def _list_windows_all():
    """Cua so dang mo: thu wmctrl truoc, neu khong co thi xdotool."""
    wins = _wmctrl_list()
    if wins:
        return wins
    return _xdotool_list()


def _find_window(title_contains):
    """Tra dict cua so dau tien co ten chua title_contains (khong phan
    biet hoa/thuong), hoac None."""
    needle = (title_contains or "").lower()
    for win in _list_windows_all():
        if needle in win.get("title", "").lower():
            return win
    return None



def focus_window(config, title_contains: str):
    require(config, "input")
    win = _find_window(title_contains)
    if not win:
        raise MangoError("WINDOW_NOT_FOUND",
                         f"Khong tim thay cua so chua '{title_contains}'.",
                         retryable=True)
    if shutil.which("wmctrl") is not None:
        rc, _out, err = _run(["wmctrl", "-i", "-a", win["id"]], timeout=15)
        if rc != 0:
            raise MangoError("FOCUS_FAILED",
                             f"Khong dua cua so len truoc: {err.strip()[:200]}",
                             retryable=False)
    else:
        _require_input_backend()
        rc, _out, err = _run(["xdotool", "windowactivate", "--sync",
                              win["id"]], timeout=15)
        if rc != 0:
            raise MangoError("FOCUS_FAILED",
                             f"Khong dua cua so len truoc: {err.strip()[:200]}",
                             retryable=False)
    return {"ok": True, "title_contains": title_contains}



def wait_for_window(config, title_contains: str, timeout_seconds: float = 10.0, must_be_active: bool = False):
    require(config, "input")
    deadline = time.time() + float(timeout_seconds)
    while True:
        win = _find_window(title_contains)
        if win:
            return {"found": True, "app": win.get("app", ""),
                    "title_contains": title_contains}
        if time.time() >= deadline:
            return {"found": False, "title_contains": title_contains}
        time.sleep(0.5)



def close_window(config, title_contains: str):
    """Dong cua so: wmctrl -c hoac xdotool windowclose (best-effort,
    tuy app — giong dong bang nut X)."""
    require(config, "input")
    win = _find_window(title_contains)
    if not win:
        raise MangoError("WINDOW_NOT_FOUND",
                         f"Khong tim thay cua so chua '{title_contains}'.",
                         retryable=True)
    if shutil.which("wmctrl") is not None:
        rc, _out, err = _run(["wmctrl", "-i", "-c", win["id"]], timeout=15)
    else:
        _require_input_backend()
        rc, _out, err = _run(["xdotool", "windowclose", win["id"]],
                             timeout=15)
    if rc != 0:
        raise MangoError("CLOSE_FAILED",
                         f"Khong dong duoc cua so: {err.strip()[:200]}",
                         retryable=False)
    return {"ok": True, "title_contains": title_contains}



def set_window_state(config, title_contains: str, state: str = None,
                     x: int = None, y: int = None, width: int = None, height: int = None):
    """Doi trang thai cua so: minimized / maximized / restored /
    fullscreen, hoac doi vi tri/kich thuoc (x, y, width, height).
    Dung wmctrl (uu tien) hoac xdotool."""
    require(config, "input")
    win = _find_window(title_contains)
    if not win:
        raise MangoError("WINDOW_NOT_FOUND",
                         f"Khong tim thay cua so chua '{title_contains}'.",
                         retryable=True)
    st = (state or "").lower()
    if st not in ("", "minimized", "maximized", "restored", "fullscreen"):
        raise invalid_args(f"state khong biet: {state!r} (minimized/maximized/restored/fullscreen)")
    if shutil.which("wmctrl") is not None:
        wid = win["id"]
        if st == "minimized":
            rc, _o, err = _run(["wmctrl", "-i", "-r", wid,
                                "-b", "add,hidden"], timeout=15)
        elif st == "maximized":
            rc, _o, err = _run(["wmctrl", "-i", "-r", wid, "-b",
                                "add,maximized_vert,maximized_horz"],
                               timeout=15)
        elif st == "restored":
            rc, _o, err = _run(["wmctrl", "-i", "-r", wid, "-b",
                                "remove,maximized_vert,maximized_horz,hidden"],
                               timeout=15)
        elif st == "fullscreen":
            rc, _o, err = _run(["wmctrl", "-i", "-r", wid, "-b",
                                "add,fullscreen"], timeout=15)
        else:
            rc, err = 0, ""
        if rc != 0:
            raise MangoError("WINDOW_STATE_FAILED",
                             f"Khong doi duoc trang thai cua so: {err.strip()[:200]}",
                             retryable=False)
        if x is not None and y is not None:
            nx, ny = int(x), int(y)
            nw = int(width) if width is not None else win["width"]
            nh = int(height) if height is not None else win["height"]
            rc, _o, err = _run(["wmctrl", "-i", "-r", wid, "-e",
                                f"0,{nx},{ny},{nw},{nh}"], timeout=15)
            if rc != 0:
                raise MangoError("WINDOW_STATE_FAILED",
                                 f"Khong doi duoc vi tri cua so: {err.strip()[:200]}",
                                 retryable=False)
    else:
        _require_input_backend()
        wid = win["id"]
        if st == "minimized":
            rc, _o, err = _run(["xdotool", "windowminimize", wid], timeout=15)
        elif st == "maximized":
            rc, _o, err = _run(["xdotool", "windowsize", wid, "100%", "100%"],
                               timeout=15)
        elif st == "restored":
            rc, _o, err = _run(["xdotool", "windowactivate", wid], timeout=15)
        elif st == "fullscreen":
            rc, _o, err = _run(["xdotool", "key", "F11"], timeout=15)
        else:
            rc, err = 0, ""
        if rc != 0:
            raise MangoError("WINDOW_STATE_FAILED",
                             f"Khong doi duoc trang thai cua so: {err.strip()[:200]}",
                             retryable=False)
        if x is not None and y is not None:
            rc, _o, err = _run(["xdotool", "windowmove", wid,
                                str(int(x)), str(int(y))], timeout=15)
            if rc != 0:
                raise MangoError("WINDOW_STATE_FAILED",
                                 f"Khong doi duoc vi tri cua so: {err.strip()[:200]}",
                                 retryable=False)
        if width is not None and height is not None:
            rc, _o, err = _run(["xdotool", "windowsize", wid,
                                str(int(width)), str(int(height))],
                               timeout=15)
            if rc != 0:
                raise MangoError("WINDOW_STATE_FAILED",
                                 f"Khong doi duoc kich thuoc cua so: {err.strip()[:200]}",
                                 retryable=False)
    return {"ok": True, "title_contains": title_contains, "state": state}



def open_path(config, path: str):
    """Mo file/thu muc/ung dung bang `xdg-open` (ung dung mac dinh
    cua desktop Linux)."""
    require(config, "input")
    rc, _out, err = _run(["xdg-open", path], timeout=15)
    if rc != 0:
        raise MangoError("OPEN_FAILED", f"Khong mo duoc '{path}': " + err.strip()[:200],
                         retryable=False)
    return {"ok": True, "path": path}



def activate_or_launch(config, title_contains: str, executable: str,
                       args: list = None):
    """Neu da co cua so chua title_contains thi dua len truoc, neu
    chua thi mo ung dung executable."""
    require(config, "input")
    if _find_window(title_contains):
        return focus_window(config, title_contains)
    return launch_application(config, executable, args=args)



# ---------- Clipboard ----------

def _clipboard_tool():
    """Chon cong cu clipboard: 'wl' neu dang chay Wayland va co
    wl-paste, 'xclip' / 'xsel' neu co, None neu khong co cong cu nao."""
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-paste"):
        return "wl"
    if shutil.which("xclip") is not None:
        return "xclip"
    if shutil.which("xsel") is not None:
        return "xsel"
    if shutil.which("wl-paste") is not None:
        return "wl"
    return None


def clipboard_get_text(config):
    require(config, "clipboard")
    tool = _clipboard_tool()
    if tool is None:
        raise platform_unsupported(
            "Doc clipboard can xclip/xsel (X11) hoac wl-paste (Wayland)",
            "Cai bang 'sudo apt install xclip' hoac 'sudo apt install "
            "xsel' (X11), 'sudo apt install wl-clipboard' (Wayland).")
    if tool == "wl":
        rc, out, err = _run(["wl-paste"], timeout=10)
    elif tool == "xclip":
        rc, out, err = _run(["xclip", "-selection", "clipboard", "-o"],
                            timeout=10)
    else:
        rc, out, err = _run(["xsel", "--clipboard", "--output"], timeout=10)
    if rc != 0:
        raise MangoError("CLIPBOARD_FAILED", "Khong doc duoc clipboard: "
                         + err.strip()[:200], retryable=False)
    return {"text": out}



def clipboard_set_text(config, text: str):
    require(config, "clipboard")
    tool = _clipboard_tool()
    if tool is None:
        raise platform_unsupported(
            "Ghi clipboard can xclip/xsel (X11) hoac wl-copy (Wayland)",
            "Cai bang 'sudo apt install xclip' hoac 'sudo apt install "
            "xsel' (X11), 'sudo apt install wl-clipboard' (Wayland).")
    if tool == "wl":
        rc, _out, err = _run(["wl-copy"], timeout=10, input_text=str(text))
    elif tool == "xclip":
        rc, _out, err = _run(["xclip", "-selection", "clipboard", "-i"],
                             timeout=10, input_text=str(text))
    else:
        rc, _out, err = _run(["xsel", "--clipboard", "--input"],
                             timeout=10, input_text=str(text))
    if rc != 0:
        raise MangoError("CLIPBOARD_FAILED", "Khong ghi duoc clipboard: "
                         + err.strip()[:200], retryable=False)
    return {"ok": True}



# ---------- File ----------

def list_directory(config, path: str = ".", limit: int = 200):
    require(config, "files_read")
    p = Path(path)
    if not p.is_dir():
        raise MangoError("NOT_A_DIRECTORY", f"Khong phai thu muc: {path}", retryable=False)
    rows = []
    for entry in sorted(p.iterdir(), key=lambda e: e.name.lower())[:limit]:
        try:
            st = entry.stat()
            rows.append({"name": entry.name, "path": str(entry),
                         "is_directory": entry.is_dir(), "size": st.st_size,
                         "modified": st.st_mtime})
        except OSError:
            continue
    return {"entries": rows}


def read_text_file(config, path: str, max_characters: int = 100000):
    require(config, "files_read")
    text = Path(path).read_text(encoding="utf-8", errors="strict")
    return {"path": path, "text": text[:max_characters],
            "truncated": len(text) > max_characters}


def write_text_file(config, path: str, content: str, overwrite: bool = False):
    require(config, "files_write")
    p = Path(path)
    if p.exists() and not overwrite:
        raise MangoError("ALREADY_EXISTS",
                         "File da ton tai. Dat overwrite=true neu muon ghi de.",
                         retryable=False)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return {"ok": True, "path": str(p), "bytes": p.stat().st_size}


def search_files(config, path: str, pattern: str = "*", max_results: int = 200):
    require(config, "files_read")
    base = Path(path)
    found = []
    scanned = 0
    for entry in base.rglob(pattern):
        scanned += 1
        if scanned > 20000:
            break
        found.append(str(entry))
        if len(found) >= max_results:
            break
    return {"matches": found, "scanned": scanned}


def stat_file(config, path: str):
    require(config, "files_read")
    p = Path(path)
    if not p.exists():
        raise MangoError("NOT_FOUND", f"Khong tim thay: {path}", retryable=False)
    st = p.stat()
    return {"path": str(p), "is_directory": p.is_dir(), "size": st.st_size,
            "modified": st.st_mtime, "created": st.st_birthtime
            if hasattr(st, "st_birthtime") else st.st_ctime}


def copy_file(config, source: str, destination: str, overwrite: bool = False):
    require(config, "files_write")
    import shutil as _shutil
    src, dst = Path(source), Path(destination)
    if not src.exists():
        raise MangoError("NOT_FOUND", f"Khong tim thay: {source}", retryable=False)
    if dst.exists() and not overwrite:
        raise MangoError("ALREADY_EXISTS",
                         "Dich da ton tai. Dat overwrite=true neu muon ghi de.",
                         retryable=False)
    dst.parent.mkdir(parents=True, exist_ok=True)
    _shutil.copy2(src, dst)
    return {"ok": True, "source": str(src), "destination": str(dst)}


def move_file(config, source: str, destination: str, overwrite: bool = False):
    require(config, "files_write")
    import shutil as _shutil
    src, dst = Path(source), Path(destination)
    if not src.exists():
        raise MangoError("NOT_FOUND", f"Khong tim thay: {source}", retryable=False)
    if dst.exists() and not overwrite:
        raise MangoError("ALREADY_EXISTS",
                         "Dich da ton tai. Dat overwrite=true neu muon ghi de.",
                         retryable=False)
    dst.parent.mkdir(parents=True, exist_ok=True)
    _shutil.move(str(src), str(dst))
    return {"ok": True, "source": str(src), "destination": str(dst)}


def delete_file(config, path: str):
    require(config, "files_write")
    p = Path(path)
    if not p.exists():
        raise MangoError("NOT_FOUND", f"Khong tim thay: {path}", retryable=False)
    if p.is_dir():
        import shutil as _shutil
        _shutil.rmtree(p)
    else:
        p.unlink()
    return {"ok": True, "path": str(p)}


# ---------- Admin va mo ung dung ----------

def launch_application(config, executable: str, args: list = None, cwd: str = None):
    """App trong allowlist chi can quyen input, ngoai allowlist can admin
    (giong ban Windows). Ten app Linux (vd "firefox", "gedit") duoc mo
    bang lenh trong PATH; duong dan thuc thi (/usr/bin/...) duoc chay
    truc tiep; file .desktop duoc mo bang gtk-launch/xdg-open."""
    name = Path(executable).name.lower()
    base = name[:-8] if name.endswith(".desktop") else name
    if base in config.launch_allowlist() or name in config.launch_allowlist():
        require(config, "input")
        gate = "allowlist"
    else:
        require(config, "admin")
        gate = "admin"
    if os.path.exists(executable) and not executable.endswith(".desktop"):
        proc = subprocess.Popen([executable] + list(args or []), cwd=cwd)
        return {"ok": True, "pid": proc.pid, "gate": gate}
    if executable.endswith(".desktop"):
        launcher = "gtk-launch" if shutil.which("gtk-launch") else "xdg-open"
        argv = [launcher, executable] if launcher == "gtk-launch" else \
            ["xdg-open", executable]
        rc, _out, err = _run(argv, timeout=15)
        if rc != 0:
            raise MangoError("LAUNCH_FAILED",
                             f"Khong mo duoc '{executable}': " + err.strip()[:200],
                             retryable=False)
        return {"ok": True, "pid": None, "gate": gate,
                "note": "Mo bang gtk-launch/xdg-open nen khong co PID de tra ve."}
    found = shutil.which(executable)
    if found:
        proc = subprocess.Popen([found] + list(args or []), cwd=cwd)
        return {"ok": True, "pid": proc.pid, "gate": gate}
    # Ten app chua ro: thu gtk-launch (vd "firefox" co firefox.desktop).
    if shutil.which("gtk-launch") is not None:
        rc, _out, err = _run(["gtk-launch", base] + list(args or []),
                             timeout=15)
        if rc == 0:
            return {"ok": True, "pid": None, "gate": gate,
                    "note": "Mo bang gtk-launch nen khong co PID de tra ve."}
    raise MangoError("LAUNCH_FAILED",
                     f"Khong tim thay ung dung '{executable}' (khong co trong "
                     "PATH, khong co file .desktop tuong ung).",
                     retryable=False)



def run_command(config, command: str, timeout_seconds: int = 60, shell: str = "bash"):
    """Chay lenh shell (cong quyen admin). Mac dinh shell bash (Linux);
    shell "powershell" dung `pwsh` neu may da cai, neu khong thi bao
    loi ro rang (khuyen dung bash)."""
    require(config, "admin")
    sh = (shell or "bash").lower()
    if sh in ("bash", "sh", "zsh"):
        argv = [f"/bin/{sh}", "-c", command]
    elif sh in ("powershell", "pwsh"):
        if shutil.which("pwsh") is None:
            raise platform_unsupported(
                "PowerShell (pwsh) chua cai tren may Linux nay",
                "Cai bang 'dotnet tool install' / goi Microsoft, hoac dung "
                "run_command voi shell='bash'.")
        argv = ["pwsh", "-NoProfile", "-Command", command]
    else:
        argv = ["/bin/sh", "-c", command]
    try:
        out = subprocess.run(argv, capture_output=True, text=True,
                             errors="replace", encoding="utf-8",
                             timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        raise MangoError("COMMAND_TIMEOUT", f"Lenh chay qua {timeout_seconds} giay.",
                         retryable=True)
    return {"returncode": out.returncode,
            "stdout": out.stdout[-20000:], "stderr": out.stderr[-5000:]}



def terminate_process(config, pid: int):
    require(config, "admin")
    try:
        os.kill(int(pid), signal.SIGTERM)
    except ProcessLookupError:
        raise MangoError("NOT_FOUND", f"Khong co tien trinh PID {pid}.",
                         retryable=False)
    except PermissionError:
        raise MangoError("PERMISSION_DENIED", f"Khong du quyen ket thuc PID {pid}.",
                         retryable=False)
    return {"ok": True, "pid": int(pid)}


def kill_process(config, pid: int = None, name: str = None):
    """Ket thuc mot tien trinh theo PID hoac ten (cong quyen admin)."""
    require(config, "admin")
    if pid is not None:
        return terminate_process(config, int(pid))
    if name:
        rc, out, _err = _run(["pgrep", "-x", name], timeout=10)
        pids = [int(x) for x in out.split() if x.isdigit()]
        for p in pids:
            try:
                os.kill(p, signal.SIGTERM)
            except OSError:
                pass
        return {"ok": True, "name": name, "killed": len(pids)}
    raise invalid_args("Can pid hoac name.")


def powershell(config, command: str, timeout_seconds: float = 60.0):
    """PowerShell khong co san tren Linux (chi Windows). Dung
    run_command voi shell='bash'; neu may da cai pwsh thi dung
    run_command voi shell='powershell'."""
    raise platform_unsupported(
        "PowerShell chi co tren Windows",
        "Dung run_command voi shell='bash'. Neu may da cai "
        "pwsh thi dung run_command voi shell='powershell'.")



# ---------- OCR (neu may da cai tesseract) ----------

def _ocr_png(path, tsv=False):
    """Chay tesseract tren file PNG. Tra text (hoac bang TSV neu
    tsv=True). Chua cai tesseract -> PLATFORM_UNSUPPORTED + huong dan."""
    if shutil.which("tesseract") is None:
        raise platform_unsupported(
            "OCR can tesseract (chua cai tren may Linux nay)",
            "Cai bang 'brew install tesseract' roi goi lai.")
    args = ["tesseract", path, "stdout"]
    if tsv:
        args.append("tsv")
    rc, out, err = _run(args, timeout=120)
    if rc != 0:
        raise MangoError("OCR_FAILED", "tesseract that bai: " + err.strip()[:200],
                         retryable=False)
    return out


def find_text_on_screen(config, text: str):
    """Tim chu tren man hinh bang OCR (can tesseract). Tra toa do
    cua tu dau tien khop (khong phan biet hoa/thuong)."""
    _check_lock_capture()
    require(config, "input")
    if not (text or "").strip():
        raise invalid_args("text rong.")
    path = _screenshot_png()
    try:
        tsv = _ocr_png(path, tsv=True)
        width, height = _png_size(path)
        needle = text.strip().lower()
        for line in tsv.splitlines():
            parts = line.split("\t")
            if len(parts) < 12 or not parts[11].strip():
                continue
            if needle in parts[11].strip().lower():
                try:
                    x, y = int(parts[6]), int(parts[7])
                    w, h = int(parts[8]), int(parts[9])
                except ValueError:
                    continue
                return {"found": True, "text": parts[11].strip(),
                        "x": x, "y": y, "width": w, "height": h,
                        "screen_width": width, "screen_height": height}
        return {"found": False, "text": text,
                "screen_width": width, "screen_height": height}
    finally:
        os.unlink(path)


def read_window_text(config, window_title: str, use_ocr: bool = False):
    """Doc chu tren man hinh bang OCR (can tesseract). Linux luon doc
    toan man hinh chinh (window_title chi de tuong thich API)."""
    _check_lock_capture()
    require(config, "input")
    path = _screenshot_png()
    try:
        text = _ocr_png(path)
        return {"window_title": window_title, "text": text.strip(),
                "note": "OCR toan man hinh (Linux khong cat rieng cua so)."}
    finally:
        os.unlink(path)


# ---------- Thong bao / overlay ----------

def notify_on_screen(config, text: str, seconds: int = 5):
    """Hien thong bao desktop Linux qua `notify-send` (libnotify).
    seconds: thoi gian hien (ms) — truyen qua -t."""
    require(config, "input")
    if shutil.which("notify-send") is None:
        raise platform_unsupported(
            "Thong bao desktop can notify-send (chua cai)",
            "Cai bang 'sudo apt install libnotify-bin' roi goi lai.")
    rc, _out, err = _run(["notify-send", "Mango Client", str(text),
                          "-t", str(max(1, int(seconds)) * 1000)],
                         timeout=15)
    if rc != 0:
        raise MangoError("NOTIFY_FAILED", "notify-send that bai: "
                         + err.strip()[:200], retryable=False)
    return {"ok": True, "text": text}



def set_busy_overlay(config, active: bool, message: str = ""):
    """Khong co overlay tren Linux (MangoOverlay.exe chi co tren
    Windows). Tra trang thai tat de Server biet."""
    raise platform_unsupported(
        "Busy overlay chi co tren Windows (MangoOverlay.exe)",
        "Tren Linux dung notify_on_screen de bao cho nguoi ngoi may.")


def set_display_resolution(config, width: int, height: int):
    """Doi do phan giai man hinh chinh bang `xrandr` (X11): tim output
    primary (hoac output dang connected dau tien), doi sang mode
    <width>x<height> neu mode do ton tai."""
    require(config, "input")
    if shutil.which("xrandr") is None:
        raise platform_unsupported(
            "Doi do phan giai can xrandr (chua cai / khong phai X11)",
            "Cai bang 'sudo apt install x11-xserver-utils'; tren Wayland "
            "dung cai dat Hien thi cua GNOME thay vi tool nay.")
    rc, out, err = _run(["xrandr", "--query"], timeout=10)
    if rc != 0:
        raise MangoError("XRANDR_FAILED", "xrandr that bai: "
                         + err.strip()[:200], retryable=False)
    target_mode = f"{int(width)}x{int(height)}"
    output, has_mode = "", False
    current = ""
    for line in out.splitlines():
        m = re.match(r"^(\S+) connected", line)
        if m:
            current = m.group(1)
            if "primary" in line and not output:
                output = current
            if not output:
                output = current
        elif current and line.strip().startswith(target_mode + " "):
            has_mode = True
    if not output:
        raise MangoError("NO_DISPLAY", "Khong tim thay man hinh nao dang "
                         "connected (xrandr).", retryable=False)
    if not has_mode:
        raise MangoError("MODE_NOT_FOUND",
                         f"Man hinh {output} khong co mode {target_mode} "
                         "(xem display_inventory de biet cac mode co san).",
                         retryable=False)
    rc, _o, err = _run(["xrandr", "--output", output, "--mode", target_mode],
                       timeout=15)
    if rc != 0:
        raise MangoError("XRANDR_FAILED", "xrandr doi mode that bai: "
                         + err.strip()[:200], retryable=False)
    return {"ok": True, "output": output, "mode": target_mode}



# ---------- Registry (Windows-only) ----------

def registry_get(config, path: str, name: str = None):
    """Registry chi co tren Windows. Tren Linux cai dat he thong nam
    trong `gsettings` (GNOME) — dung run_command: gsettings get <schema> <key>."""
    raise platform_unsupported(
        "Registry chi co tren Windows",
        "Tren Linux dung run_command: gsettings get <schema> <key> "
        "(vd gsettings get org.gnome.desktop.interface gtk-theme).")



def registry_set(config, path: str, name: str, value, reg_type: str = "SZ"):
    """Registry chi co tren Windows. Tren Linux dung run_command:
    gsettings set <schema> <key> <value>."""
    raise platform_unsupported(
        "Registry chi co tren Windows",
        "Tren Linux dung run_command: gsettings set <schema> <key> <value>.")



# ---------- UI Automation (chi doc duoc, qua System Events) ----------

def _ui_elements(window_title=None, timeout=30):
    """Liet ke cua so trong cay cua so X11 goc qua `xwininfo -tree
    -root`. Tra list dict {role, title, value}. Best-effort: tren
    Wayland (khong co X11) thi bao PLATFORM_UNSUPPORTED ro rang."""
    if shutil.which("xwininfo") is None:
        raise platform_unsupported(
            "Liet ke cay UI can xwininfo (X11) (chua cai / khong phai X11)",
            "Cai bang 'sudo apt install x11-utils'; tren Wayland khong "
            "co cay cua so X11 — dung screenshot + mouse_click theo toa do.")
    rc, out, err = _run(["xwininfo", "-tree", "-root"], timeout=timeout)
    if rc != 0:
        raise MangoError("XWININFO_FAILED", "xwininfo that bai: "
                         + err.strip()[:200], retryable=False)
    needle = (window_title or "").strip().lower()
    items = []
    for line in out.splitlines():
        m = re.search(r'"(.*)"', line)
        if not m:
            continue
        title = m.group(1)
        if needle and needle not in title.lower():
            continue
        items.append({"role": "window", "title": title, "value": ""})
    return items



def ui_tree(config, window_title: str = None, max_depth: int = 3, max_items: int = 120):
    """Cay UI (dang phang) cua cua so dang focus / cua so chi dinh.
    Linux tra danh sach phang cua cay cua so X11 (khong co cap
    cha-con nhu UIA Windows); max_depth khong dung duoc tren Linux."""
    require(config, "input")
    items = _ui_elements(window_title)[:max_items]
    return {"window_title": window_title or "",
            "items": items, "count": len(items),
            "note": "Linux tra danh sach phang cua cay cua so X11 (xwininfo); "
            "tren Wayland khong co cay cua so X11."}


def ui_find(config, name: str, control_type: str = None, window_title: str = None,
            max_items: int = 50):
    """Tim phan tu UI theo ten (va role neu co control_type)."""
    require(config, "input")
    if not (name or "").strip():
        raise invalid_args("name rong.")
    needle = name.strip().lower()
    items = []
    for el in _ui_elements(window_title):
        if needle not in (el.get("title", "") + " " + el.get("value", "")).lower():
            continue
        if control_type and control_type.lower() not in el.get("role", "").lower():
            continue
        items.append(el)
        if len(items) >= max_items:
            break
    return {"items": items, "count": len(items)}


def ui_click(config, name: str, control_type: str = None, window_title: str = None):
    raise platform_unsupported(
        "Click phan tu UI theo ten chua ho tro tren Linux",
        "Linux khong co API click theo ten phan tu; dung ui_find de lay "
        "ten cua so roi mouse_click theo toa do, hoac dung "
        "keyboard_hotkey de dieu khien.")



def ui_set_text(config, name: str, text: str, control_type: str = None,
                window_title: str = None):
    raise platform_unsupported(
        "Nhap chu vao phan tu UI theo ten chua ho tro tren Linux",
        "Dung ui_find + mouse_click vao o nhap roi keyboard_type.")



def ui_get_text(config, name: str, control_type: str = None, window_title: str = None):
    raise platform_unsupported(
        "Doc chu phan tu UI theo ten chua ho tro tren Linux",
        "Dung ui_find (tra ca title + value cua phan tu khop).")



def find_controls(config, window_title: str, text_contains: str = None,
                  max_items: int = 50):
    raise platform_unsupported(
        "find_controls (Win32 handle) chi co tren Windows",
        "Tren Linux dung ui_find (tra role/title/value cua phan tu khop).")



def click_control(config, handle: int):
    raise platform_unsupported(
        "click_control (Win32 handle) chi co tren Windows",
        "Tren Linux khong co handle cua so; dung mouse_click theo toa do.")



def set_control_text(config, handle: int, text: str):
    raise platform_unsupported(
        "set_control_text (Win32 handle) chi co tren Windows",
        "Tren Linux dung mouse_click vao o nhap roi keyboard_type.")



def get_control_text(config, handle: int):
    raise platform_unsupported(
        "get_control_text (Win32 handle) chi co tren Windows",
        "Tren Linux dung ui_find (tra title + value cua phan tu khop).")



def click_label(config, label: int):
    raise platform_unsupported(
        "click_label (nhan overlay cua Windows) chi co tren Windows",
        "Tren Linux dung snapshot + mouse_click theo toa do.")



def multi_click(config, labels: list, press_ctrl: bool = True):
    raise platform_unsupported(
        "multi_click (nhan overlay cua Windows) chi co tren Windows",
        "Tren Linux dung mouse_click tung diem (giu Ctrl neu can: "
        "keyboard_hotkey ['ctrl'] truoc moi click).")



# ---------- Input sequence / workflows ----------

def _validate_action(action):
    known = {"click", "move", "drag", "path", "type", "hotkey", "scroll",
             "focus", "wait_window", "sleep"}
    if action.get("type") not in known:
        raise invalid_args(f"type khong hop le: {action.get('type')!r}, hop le: {sorted(known)}")


def _run_action(config, action):
    _validate_action(action)
    t = action["type"]
    if t == "click":
        mouse_click(config, action.get("x"), action.get("y"),
                    action.get("button", "left"), action.get("clicks", 1))
    elif t == "move":
        mouse_move(config, action["x"], action["y"])
    elif t == "drag":
        mouse_drag(config, action["from_x"], action["from_y"],
                   action["to_x"], action["to_y"], action.get("duration_seconds", 0.5))
    elif t == "path":
        mouse_path(config, action["points"], action.get("total_duration_seconds", 1.0))
    elif t == "type":
        keyboard_type(config, action["text"], action.get("interval_seconds", 0.005))
    elif t == "hotkey":
        keyboard_hotkey(config, action["keys"])
    elif t == "scroll":
        mouse_scroll(config, action["clicks"])
    elif t == "focus":
        focus_window(config, action["title_contains"])
    elif t == "wait_window":
        res = wait_for_window(config, action["title_contains"],
                              action.get("timeout_seconds", 10.0))
        if not res["found"]:
            raise MangoError("WINDOW_NOT_FOUND", "Het thoi gian cho cua so.",
                             retryable=True)
    elif t == "sleep":
        time.sleep(float(action["seconds"]))


def input_sequence(config, actions: list, step_delay_ms: int = 20, dry_run: bool = False):
    """Chay mot chum hanh dong trong mot lan goi (giong ban Windows):
    click / move / drag / path / type / hotkey / scroll / focus /
    wait_window / sleep."""
    require(config, "input")
    if not isinstance(actions, list) or not actions:
        raise invalid_args("actions phai la mot mang khac rong")
    if len(actions) > 500:
        raise invalid_args("toi da 500 hanh dong trong mot lan goi")
    results = []
    stopped = False
    for idx, action in enumerate(actions):
        if stopped:
            results.append({"index": idx, "ok": False, "skipped": True})
            continue
        try:
            if dry_run:
                _validate_action(action)
                results.append({"index": idx, "ok": True, "dry_run": True})
            else:
                _run_action(config, action)
                results.append({"index": idx, "ok": True})
        except MangoError as exc:
            results.append({"index": idx, "ok": False, "error": exc.to_dict()})
            if action.get("stop_on_error"):
                stopped = True
        except Exception as exc:  # noqa: BLE001 - ghi vao execution log
            results.append({"index": idx, "ok": False,
                            "error": {"code": "INTERNAL", "message": str(exc),
                                      "detail": "", "retryable": False}})
            if action.get("stop_on_error"):
                stopped = True
        if step_delay_ms:
            time.sleep(step_delay_ms / 1000)
    return {"total": len(actions),
            "succeeded": sum(1 for r in results if r["ok"]),
            "results": results}


# ----- Thu vien workflow: quy trinh luu san, chay lai nguyen khoi -----

_WORKFLOW_DIR = Path(__file__).resolve().parent.parent / "workflows"
_WORKFLOW_BLOCKED = {"run_workflow", "run_saved_workflow", "save_workflow", "delete_workflow"}


def _workflow_path(name: str) -> Path:
    safe = "".join(ch for ch in name if ch.isalnum() or ch in "-_ ").strip()
    if not safe:
        raise MangoError("INVALID_ARGUMENT", "Ten workflow khong hop le.")
    return _WORKFLOW_DIR / f"{safe}.json"


def _substitute_prev(value, prev_json: str):
    if isinstance(value, str):
        return value.replace("{{prev}}", prev_json)
    if isinstance(value, list):
        return [_substitute_prev(v, prev_json) for v in value]
    if isinstance(value, dict):
        return {k: _substitute_prev(v, prev_json) for k, v in value.items()}
    return value


def run_workflow(config, steps: list):
    """Chay mot chuoi buoc ngay tren may trong MOT lan goi.

    Moi buoc: {"tool": ten tool, "args": {...}, "retries": 0,
    "on_error": "stop"|"continue"}. Trong args, chuoi "{{prev}}" duoc
    thay bang ket qua JSON cua buoc lien truoc. Giong ban Windows."""
    require(config, "input")
    results = []
    prev = None
    ok_all = True
    for idx, step in enumerate(steps):
        tool_name = step.get("tool", "")
        args = step.get("args", {}) or {}
        retries = int(step.get("retries", 0))
        on_error = step.get("on_error", "stop")
        fn = globals().get(tool_name)
        if tool_name in _WORKFLOW_BLOCKED or not callable(fn):
            entry = {"step": idx + 1, "tool": tool_name, "ok": False,
                     "error": "TOOL_NOT_ALLOWED_OR_UNKNOWN"}
            results.append(entry)
            ok_all = False
            if on_error == "stop":
                break
            continue
        if prev is not None:
            args = _substitute_prev(args, json.dumps(prev, ensure_ascii=False)[:1500])
        attempts, last_error, value = 0, None, None
        while attempts <= retries:
            attempts += 1
            try:
                value = fn(config, **args)
                last_error = None
                break
            except Exception as exc:  # noqa: BLE001 - ghi vao execution log
                last_error = str(getattr(exc, "message", exc))[:300]
                if attempts <= retries:
                    time.sleep(0.5)
        if last_error is None:
            prev = value
            results.append({"step": idx + 1, "tool": tool_name, "ok": True,
                            "attempts": attempts,
                            "result": json.dumps(value, ensure_ascii=False, default=str)[:400]})
        else:
            ok_all = False
            results.append({"step": idx + 1, "tool": tool_name, "ok": False,
                            "attempts": attempts, "error": last_error})
            if on_error == "stop":
                break
    return {"ok": ok_all, "steps": results, "completed": len(results)}


def save_workflow(config, name: str, steps: list, description: str = ""):
    """Luu mot workflow dat ten len may de chay lai nhieu lan."""
    require(config, "files_write")
    _WORKFLOW_DIR.mkdir(parents=True, exist_ok=True)
    path = _workflow_path(name)
    path.write_text(json.dumps({"name": name, "description": description, "steps": steps},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "name": name, "steps": len(steps), "path": str(path)}


def list_workflows(config):
    require(config, "input")
    out = []
    if _WORKFLOW_DIR.exists():
        for f in sorted(_WORKFLOW_DIR.glob("*.json")):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                out.append({"name": data.get("name", f.stem),
                            "description": data.get("description", ""),
                            "steps": len(data.get("steps", []))})
            except Exception:
                continue
    return {"workflows": out, "count": len(out)}


def run_saved_workflow(config, name: str):
    """Chay mot workflow da luu bang save_workflow."""
    require(config, "input")
    path = _workflow_path(name)
    if not path.exists():
        raise MangoError("NOT_FOUND", f"Chua co workflow ten '{name}'.", retryable=False)
    data = json.loads(path.read_text(encoding="utf-8"))
    return run_workflow(config, data.get("steps", []))


def delete_workflow(config, name: str):
    require(config, "files_write")
    path = _workflow_path(name)
    if path.exists():
        path.unlink()
    return {"ok": True, "name": name}


# ---------- desktop_* : agent-desktop.exe chi co tren Windows ----------

def _desktop_stub(name):
    def _fn(config, *args, **kwargs):
        raise platform_unsupported(
            f"tool {name} can agent-desktop.exe (chi co tren Windows)",
            "Tren Linux dung tool tuong duong khong co tien to desktop_ "
            "(vd desktop_click -> mouse_click, desktop_list_windows -> "
            "list_windows, desktop_snapshot -> screenshot).")
    _fn.__name__ = name
    return _fn


for _name in ("desktop_status", "desktop_snapshot", "desktop_find",
              "desktop_get", "desktop_click", "desktop_double_click",
              "desktop_right_click", "desktop_type", "desktop_set_value",
              "desktop_clear", "desktop_select", "desktop_toggle",
              "desktop_scroll", "desktop_press", "desktop_launch",
              "desktop_list_apps", "desktop_list_windows",
              "desktop_focus_window", "desktop_wait",
              "desktop_clipboard_get", "desktop_clipboard_set"):
    globals()[_name] = _desktop_stub(_name)
del _name, _desktop_stub
