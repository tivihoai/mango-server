"""Toan bo logic tool cua Mango Client macOS, doc lap voi tang giao van.

Cung hop dong nhu mangoengine/core.py tren Windows: moi ham nhan
(config, ...) va tra dict ket qua hoac nem MangoError co cau truc.
ServerLink + Server khong phai doi gi — ten tool, tham so va dang
tra ve giu nguyen het muc co the; chi khac cach lam ben trong
(lenh macOS thay vi Win32/WMI).

Cach lam tren macOS (khong them dependency, chi dung thu macOS co san
+ Python chuan):
- Chup man hinh / doc pixel: `screencapture` + giai ma PNG bang
  Python thuan (zlib). Resize bang `sips`.
- Chuot / ban phim: CoreGraphics qua ctypes (CGEventPost) — khong can
  cai them gi. CAN QUYEN Accessibility (xem README-macOS.md).
- Cua so / UI (chi doc): AppleScript qua `osascript` (System Events).
- Clipboard: `pbcopy` / `pbpaste`.
- He thong: `sw_vers`, `sysctl`, `vm_stat`, `df`, `system_profiler`, `ps`.
- OCR (find_text_on_screen / read_window_text): dung `tesseract` NEU
  may da cai (brew install tesseract); chua cai thi bao ro loi
  PLATFORM_UNSUPPORTED thay vi crash.

Tool chi co tren Windows (registry, PowerShell, agent-desktop.exe, ...) duoc stub ro rang: tra loi PLATFORM_UNSUPPORTED "khong ho tro tren macOS" thay vi crash. Rieng bo desktop_* da co ban that tren macOS tu 2.2.3 (xem desktop_mac.py). Rieng bo desktop_* da co ban that tren macOS tu 2.2.3 (xem desktop_mac.py). Rieng bo desktop_* da co ban that tren macOS tu 2.2.3 (xem desktop_mac.py). Rieng bo desktop_* da co ban that tren macOS tu 2.2.3 (xem desktop_mac.py). Rieng bo desktop_* da co ban that tren macOS tu 2.2.3 (xem desktop_mac.py). Rieng bo desktop_* da co ban that tren macOS tu 2.2.3 (xem desktop_mac.py). Rieng bo desktop_* da co ban that tren macOS tu 2.2.3 (xem desktop_mac.py). Rieng bo desktop_* da co ban that tren macOS tu 2.2.3 (xem desktop_mac.py). Rieng bo desktop_* da co ban that tren macOS tu 2.2.3 (xem desktop_mac.py).
"""
import base64
import ctypes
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

VERSION = "2.3.0"

STARTED_AT = time.time()

# Shell Tunnel DA GO (2.2.1, giong ban Windows): khong co SSH server
# nao trong client; tunnel_status/tunnel_info ben duoi luon bao "da go".
TUNNEL_CONTROLLER = None

# macOS khong co che do khoa may cua Mango (khoa den man hinh / tam
# ngung input nhu ban Windows) — cac ham _check_lock_* la no-op.
LOCK_CONTROLLER = None

# ----- Phan loai tool: giong het ban Windows (de ServerLink + scope
# khong phai doi). Tool can desktop/input deu chay truc tiep trong
# process tren macOS (khong co session 0 / SYSTEM nhu Windows).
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
    # agent-desktop CLI (Windows-only): stub tren macOS
    "desktop_status", "desktop_snapshot", "desktop_find", "desktop_get",
    "desktop_click", "desktop_double_click", "desktop_right_click",
    "desktop_type", "desktop_set_value", "desktop_clear", "desktop_select",
    "desktop_toggle", "desktop_scroll", "desktop_press", "desktop_launch",
    "desktop_list_apps", "desktop_list_windows", "desktop_focus_window",
    "desktop_wait", "desktop_clipboard_get", "desktop_clipboard_set",
    # Assist 2.3.0: background/guide/dry-run/stream/instant/batch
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


def _osascript(script, timeout=30):
    """Chay 1 doan AppleScript qua `osascript -e`, tra stdout (strip).
    Loi AppleScript -> MangoError APPLESCRIPT_ERROR."""
    rc, out, err = _run(["osascript", "-e", script], timeout=timeout)
    if rc != 0:
        raise MangoError("APPLESCRIPT_ERROR",
                         "AppleScript that bai: " + (err.strip().splitlines() or [""])[0][:300],
                         detail=err.strip()[:500], retryable=False)
    return out.strip()


def _applescript_quote(text: str) -> str:
    """Escape chuoi de dua vao literal \"...\" cua AppleScript."""
    return str(text).replace("\\", "\\\\").replace('"', '\\"')


# ---------- CoreGraphics qua ctypes (chuot / ban phim that) ----------

_CG = None
_CG_FAILED = False

# Loai su kien chuot CoreGraphics (CGEventType).
_CG_MOUSE_MOVED = 5
_CG_LEFT_DOWN, _CG_LEFT_UP = 1, 2
_CG_RIGHT_DOWN, _CG_RIGHT_UP = 3, 4
_CG_LEFT_DRAGGED = 6
_CG_RIGHT_DRAGGED = 8
_CG_OTHER_DOWN, _CG_OTHER_UP, _CG_OTHER_DRAGGED = 25, 26, 27
_CG_MOUSE_LEFT, _CG_MOUSE_RIGHT, _CG_MOUSE_CENTER = 0, 1, 2
# Co modifier (CGEventFlags).
_FLAG_COMMAND = 0x100000
_FLAG_SHIFT = 0x20000
_FLAG_OPTION = 0x80000
_FLAG_CONTROL = 0x40000
# Truong so nguyen cua event (CGEventField): so lan click.
_FIELD_CLICK_STATE = 1

# Ma phim ao macOS (kVK_*). Chi can nhung phim thuong gap.
_KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7,
    "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15,
    "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22,
    "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29,
    "]": 30, "o": 31, "u": 32, "[": 33, "p": 35, "return": 36, "enter": 36,
    "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43,
    "/": 44, "n": 45, "m": 46, ".": 47, "tab": 48, "space": 49,
    "`": 50, "delete": 51, "backspace": 51, "escape": 53, "esc": 53,
    "command": 55, "cmd": 55, "shift": 56, "capslock": 57,
    "option": 58, "alt": 58, "control": 59, "ctrl": 59,
    "rightshift": 60, "rightoption": 61, "rightcontrol": 62,
    "f5": 96, "f6": 97, "f7": 98, "f3": 99, "f8": 100, "f9": 101,
    "f11": 103, "f13": 105, "f16": 106, "f14": 107, "f10": 109,
    "f12": 111, "f15": 113, "help": 114, "home": 115, "pageup": 116,
    "forwarddelete": 117, "f4": 118, "end": 119, "f2": 120,
    "pagedown": 121, "f1": 122, "left": 123, "right": 124,
    "down": 125, "up": 126,
}
_MODIFIER_FLAGS = {
    "command": _FLAG_COMMAND, "cmd": _FLAG_COMMAND,
    "shift": _FLAG_SHIFT, "option": _FLAG_OPTION, "alt": _FLAG_OPTION,
    "control": _FLAG_CONTROL, "ctrl": _FLAG_CONTROL,
}


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


def _cg():
    """Nap CoreGraphics.framework (lazy, cache). Loi -> MangoError ro rang
    (chi chay duoc tren macOS that; tren Linux dev thi bao loi)."""
    global _CG, _CG_FAILED
    if _CG is not None:
        return _CG
    if _CG_FAILED:
        raise MangoError("PLATFORM_UNSUPPORTED",
                         "CoreGraphics khong co san (can chay tren macOS that).",
                         retryable=False)
    try:
        lib = ctypes.CDLL(
            "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    except OSError:
        _CG_FAILED = True
        raise MangoError("PLATFORM_UNSUPPORTED",
                         "Khong nap duoc CoreGraphics.framework (can chay tren macOS that).",
                         retryable=False)
    lib.CGEventCreateMouseEvent.restype = ctypes.c_void_p
    lib.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                            _CGPoint, ctypes.c_uint32]
    lib.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
    lib.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16,
                                               ctypes.c_bool]
    lib.CGEventKeyboardSetUnicodeString.restype = None
    lib.CGEventKeyboardSetUnicodeString.argtypes = [ctypes.c_void_p,
                                                    ctypes.c_size_t,
                                                    ctypes.c_void_p]
    lib.CGEventSetFlags.restype = None
    lib.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
    lib.CGEventSetIntegerValueField.restype = None
    lib.CGEventSetIntegerValueField.argtypes = [ctypes.c_void_p,
                                                ctypes.c_uint32,
                                                ctypes.c_int64]
    lib.CGEventPost.restype = None
    lib.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    lib.CFRelease.restype = None
    lib.CFRelease.argtypes = [ctypes.c_void_p]
    try:
        # CGEventCreateScrollWheelEvent la ham variadic; goi voi 1 banh xe.
        lib.CGEventCreateScrollWheelEvent.restype = ctypes.c_void_p
        lib.CGEventCreateScrollWheelEvent.argtypes = [ctypes.c_void_p,
                                                      ctypes.c_uint32,
                                                      ctypes.c_uint32,
                                                      ctypes.c_int32]
    except Exception:
        pass
    _CG = lib
    return lib


def _cg_post_mouse(event_type, x, y, button=_CG_MOUSE_LEFT, click_state=0):
    lib = _cg()
    ev = lib.CGEventCreateMouseEvent(None, event_type, _CGPoint(float(x), float(y)),
                                     button)
    if not ev:
        raise MangoError("CG_EVENT_FAILED", "Khong tao duoc su kien chuot CoreGraphics.",
                         retryable=False)
    try:
        if click_state:
            lib.CGEventSetIntegerValueField(ev, _FIELD_CLICK_STATE, click_state)
        lib.CGEventPost(0, ev)  # 0 = kCGHIDEventTap
    finally:
        lib.CFRelease(ev)


def _cg_scroll(clicks):
    lib = _cg()
    try:
        ev = lib.CGEventCreateScrollWheelEvent(None, 1, 1, int(clicks))
    except Exception as exc:
        raise MangoError("CG_EVENT_FAILED", f"Khong tao duoc su kien cuon: {exc}",
                         retryable=False)
    if not ev:
        raise MangoError("CG_EVENT_FAILED", "Khong tao duoc su kien cuon CoreGraphics.",
                         retryable=False)
    try:
        lib.CGEventPost(0, ev)
    finally:
        lib.CFRelease(ev)


def _cg_key(keycode, down, flags=0):
    lib = _cg()
    ev = lib.CGEventCreateKeyboardEvent(None, keycode, down)
    if not ev:
        raise MangoError("CG_EVENT_FAILED", "Khong tao duoc su kien phim CoreGraphics.",
                         retryable=False)
    try:
        if flags:
            lib.CGEventSetFlags(ev, flags)
        lib.CGEventPost(0, ev)
    finally:
        lib.CFRelease(ev)


def _cg_type_char(ch):
    """Go 1 ky tu Unicode (keycode 0 + chuoi Unicode)."""
    lib = _cg()
    buf = ch.encode("utf-16-le")
    ev = lib.CGEventCreateKeyboardEvent(None, 0, True)
    if not ev:
        raise MangoError("CG_EVENT_FAILED", "Khong tao duoc su kien phim CoreGraphics.",
                         retryable=False)
    try:
        lib.CGEventKeyboardSetUnicodeString(ev, len(ch), buf)
        lib.CGEventPost(0, ev)
    finally:
        lib.CFRelease(ev)
    ev = lib.CGEventCreateKeyboardEvent(None, 0, False)
    try:
        lib.CGEventKeyboardSetUnicodeString(ev, len(ch), buf)
        lib.CGEventPost(0, ev)
    finally:
        lib.CFRelease(ev)


# ---------- PNG thuan Python (doc pixel tu anh screencapture) ----------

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
    Dung cho get_pixel_color / find_color / count_color. screencapture
    tren macOS thuong ra PNG RGBA 8-bit nen duong nay la du."""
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


def _screencapture_png(timeout=30):
    """Chup man hinh chinh bang `screencapture -x`, tra duong dan file
    PNG tam (nguoi goi tu xoa). Can quyen Screen Recording (macOS
    10.15+): chua cap thi screencapture tra anh den / loi — bao ro."""
    fd, path = tempfile.mkstemp(suffix=".png", prefix="mango-shot-")
    os.close(fd)
    rc, _out, err = _run(["screencapture", "-x", "-t", "png", path],
                         timeout=timeout)
    if rc != 0 or not os.path.exists(path) or os.path.getsize(path) == 0:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise MangoError(
            "SCREENSHOT_FAILED",
            "Chup man hinh that bai (co the chua cap quyen Screen Recording "
            "cho Terminal/Python: System Settings -> Privacy & Security -> "
            "Screen Recording). " + err.strip()[:200],
            retryable=False)
    return path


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
                "vao may qua Mango nua; dung macOS Screen Sharing / SSH "
                "rieng cua may neu can.",
    }


def lock_status(config):
    """Trang thai che do khoa may. macOS khong co LockController cua
    Mango: luon bao theo config (mac dinh tat)."""
    lock_cfg = config.data.get("lock", {}) or {}
    return {"enabled": bool(lock_cfg.get("enabled", False)), "state": "off",
            "password_set": bool(lock_cfg.get("password_sha256")),
            "pause_minutes": lock_cfg.get("pause_minutes", 15),
            "screen_mode": lock_cfg.get("screen_mode", "visible"),
            "agent_input_blocked": False, "agent_capture_blocked": False,
            "note": "macOS khong co che do khoa may cua Mango (chi doc trang thai). "
                    "Khoa man hinh macOS: Cmd+Ctrl+Q."}


def _sysctl(name):
    rc, out, _err = _run(["sysctl", "-n", name], timeout=10)
    return out.strip() if rc == 0 else ""


def system_info(config):
    """Thong tin may macOS: sw_vers + sysctl + vm_stat + df +
    system_profiler (GPU/man hinh). Tat ca best-effort."""
    _sw_vers = {}
    rc, out, _err = _run(["sw_vers"], timeout=10)
    if rc == 0:
        for line in out.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                _sw_vers[k.strip()] = v.strip()
    cpu_model = _sysctl("machdep.cpu.brand_string") or platform.processor() or ""
    try:
        cpu_cores = int(_sysctl("hw.physicalcpu") or 0) or os.cpu_count() or 0
    except ValueError:
        cpu_cores = os.cpu_count() or 0
    try:
        cpu_logical = int(_sysctl("hw.logicalcpu") or 0) or os.cpu_count() or 0
    except ValueError:
        cpu_logical = os.cpu_count() or 0
    try:
        freq = int(_sysctl("hw.cpufrequency") or 0)
        cpu_ghz = round(freq / 1e9, 2) if freq else None
    except ValueError:
        cpu_ghz = None
    # RAM: vm_stat (don vi page, thuong 16384 byte tren Apple Silicon).
    mem_total_gb, mem_used_gb, mem_detail = 0.0, 0.0, []
    try:
        total_bytes = int(_sysctl("hw.memsize") or 0)
        mem_total_gb = round(total_bytes / (1024 ** 3), 2)
    except ValueError:
        total_bytes = 0
    try:
        rc, out, _err = _run(["vm_stat"], timeout=10)
        pages = {}
        page_size = 16384
        if rc == 0:
            m = re.search(r"page size of (\d+) bytes", out)
            if m:
                page_size = int(m.group(1))
            for line in out.splitlines():
                mm = re.match(r"\s*([^:]+):\s*(\d+)", line)
                if mm:
                    pages[mm.group(1).strip()] = int(mm.group(2))
        used_pages = (pages.get("Pages active", 0) + pages.get("Pages wired down", 0)
                      + pages.get("Pages occupied by compressor", 0))
        free_pages = pages.get("Pages free", 0) + pages.get("Pages inactive", 0)
        mem_used_gb = round(used_pages * page_size / (1024 ** 3), 2)
        mem_detail = [
            {"label": "total", "size_gb": mem_total_gb},
            {"label": "used", "size_gb": mem_used_gb},
            {"label": "free", "size_gb": round(free_pages * page_size / (1024 ** 3), 2)},
        ]
    except MangoError:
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
    # GPU: system_profiler SPDisplaysDataType.
    gpu, gpu_note = [], ""
    try:
        rc, out, _err = _run(["system_profiler", "SPDisplaysDataType", "-json"],
                             timeout=30)
        if rc == 0:
            data = json.loads(out)
            for entry in data.get("SPDisplaysDataType", []):
                gpu.append({"name": entry.get("sppci_model", "")
                            or entry.get("_name", ""),
                            "vendor": entry.get("spdisplays_vendor", "")})
        if not gpu:
            gpu_note = "Khong doc duoc GPU tu system_profiler."
    except (MangoError, ValueError, KeyError):
        gpu_note = "Khong doc duoc GPU (system_profiler loi)."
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
    return {
        "os": platform.platform(),
        "macos_version": _sw_vers.get("ProductVersion", ""),
        "macos_build": _sw_vers.get("BuildVersion", ""),
        "hostname": platform.node(),
        "user": os.environ.get("USER", ""),
        "cpu_logical": cpu_logical,
        "cpu_model": cpu_model,
        "cpu_cores": cpu_cores,
        "cpu_ghz": cpu_ghz,
        "cpu_percent": cpu_percent,
        "memory_used_gb": mem_used_gb,
        "memory_detail": mem_detail,
        "gpu": gpu,
        "gpu_note": gpu_note,
        "disks": disks,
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
    """Danh sach man hinh qua system_profiler SPDisplaysDataType."""
    require(config, "input")
    displays = []
    try:
        rc, out, _err = _run(["system_profiler", "SPDisplaysDataType", "-json"],
                             timeout=30)
        if rc == 0:
            data = json.loads(out)
            for entry in data.get("SPDisplaysDataType", []):
                displays.append({
                    "name": entry.get("_name", ""),
                    "model": entry.get("sppci_model", ""),
                    "resolution": entry.get("spdisplays_resolution", ""),
                    "main": entry.get("spdisplays_main", "") == "spdisplays_yes",
                    "vendor": entry.get("spdisplays_vendor", ""),
                })
    except (MangoError, ValueError, KeyError):
        pass
    if not displays:
        # Fallback: kich thuoc man hinh chinh tu screencapture.
        try:
            path = _screencapture_png()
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



def _list_windows_script():
    """AppleScript liet ke cua so (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines`. AppleScript khong
    phan biet hoa/thuong nen `outLines` == `outlines` (so nhieu cua
    lop `outline` trong System Events) -> loi -10006 "Can't set every
    outline to {}" o ca list_windows va _ui_elements.
    """
    return """
tell application "System Events"
  set resLines to {}
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        try
          set wName to name of w
          set wPos to position of w
          set wSize to size of w
          set end of resLines to (name of p) & (character id 31) & wName & (character id 31) & (item 1 of wPos) & (character id 31) & (item 2 of wPos) & (character id 31) & (item 1 of wSize) & (character id 31) & (item 2 of wSize)
        end try
      end repeat
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _list_windows_script():
    """AppleScript liet ke cua so (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines`. AppleScript khong
    phan biet hoa/thuong nen `outLines` == `outlines` (so nhieu cua
    lop `outline` trong System Events) -> loi -10006 "Can't set every
    outline to {}" o ca list_windows va _ui_elements.
    """
    return """
tell application "System Events"
  set resLines to {}
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        try
          set wName to name of w
          set wPos to position of w
          set wSize to size of w
          set end of resLines to (name of p) & (character id 31) & wName & (character id 31) & (item 1 of wPos) & (character id 31) & (item 2 of wPos) & (character id 31) & (item 1 of wSize) & (character id 31) & (item 2 of wSize)
        end try
      end repeat
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _list_windows_script():
    """AppleScript liet ke cua so (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines`. AppleScript khong
    phan biet hoa/thuong nen `outLines` == `outlines` (so nhieu cua
    lop `outline` trong System Events) -> loi -10006 "Can't set every
    outline to {}" o ca list_windows va _ui_elements.
    """
    return """
tell application "System Events"
  set resLines to {}
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        try
          set wName to name of w
          set wPos to position of w
          set wSize to size of w
          set end of resLines to (name of p) & (character id 31) & wName & (character id 31) & (item 1 of wPos) & (character id 31) & (item 2 of wPos) & (character id 31) & (item 1 of wSize) & (character id 31) & (item 2 of wSize)
        end try
      end repeat
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _list_windows_script():
    """AppleScript liet ke cua so (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines`. AppleScript khong
    phan biet hoa/thuong nen `outLines` == `outlines` (so nhieu cua
    lop `outline` trong System Events) -> loi -10006 "Can't set every
    outline to {}" o ca list_windows va _ui_elements.
    """
    return """
tell application "System Events"
  set resLines to {}
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        try
          set wName to name of w
          set wPos to position of w
          set wSize to size of w
          set end of resLines to (name of p) & (character id 31) & wName & (character id 31) & (item 1 of wPos) & (character id 31) & (item 2 of wPos) & (character id 31) & (item 1 of wSize) & (character id 31) & (item 2 of wSize)
        end try
      end repeat
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _list_windows_script():
    """AppleScript liet ke cua so (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines`. AppleScript khong
    phan biet hoa/thuong nen `outLines` == `outlines` (so nhieu cua
    lop `outline` trong System Events) -> loi -10006 "Can't set every
    outline to {}" o ca list_windows va _ui_elements.
    """
    return """
tell application "System Events"
  set resLines to {}
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        try
          set wName to name of w
          set wPos to position of w
          set wSize to size of w
          set end of resLines to (name of p) & (character id 31) & wName & (character id 31) & (item 1 of wPos) & (character id 31) & (item 2 of wPos) & (character id 31) & (item 1 of wSize) & (character id 31) & (item 2 of wSize)
        end try
      end repeat
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _list_windows_script():
    """AppleScript liet ke cua so (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines`. AppleScript khong
    phan biet hoa/thuong nen `outLines` == `outlines` (so nhieu cua
    lop `outline` trong System Events) -> loi -10006 "Can't set every
    outline to {}" o ca list_windows va _ui_elements.
    """
    return """
tell application "System Events"
  set resLines to {}
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        try
          set wName to name of w
          set wPos to position of w
          set wSize to size of w
          set end of resLines to (name of p) & (character id 31) & wName & (character id 31) & (item 1 of wPos) & (character id 31) & (item 2 of wPos) & (character id 31) & (item 1 of wSize) & (character id 31) & (item 2 of wSize)
        end try
      end repeat
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _list_windows_script():
    """AppleScript liet ke cua so (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines`. AppleScript khong
    phan biet hoa/thuong nen `outLines` == `outlines` (so nhieu cua
    lop `outline` trong System Events) -> loi -10006 "Can't set every
    outline to {}" o ca list_windows va _ui_elements.
    """
    return """
tell application "System Events"
  set resLines to {}
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        try
          set wName to name of w
          set wPos to position of w
          set wSize to size of w
          set end of resLines to (name of p) & (character id 31) & wName & (character id 31) & (item 1 of wPos) & (character id 31) & (item 2 of wPos) & (character id 31) & (item 1 of wSize) & (character id 31) & (item 2 of wSize)
        end try
      end repeat
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _list_windows_script():
    """AppleScript liet ke cua so (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines`. AppleScript khong
    phan biet hoa/thuong nen `outLines` == `outlines` (so nhieu cua
    lop `outline` trong System Events) -> loi -10006 "Can't set every
    outline to {}" o ca list_windows va _ui_elements.
    """
    return """
tell application "System Events"
  set resLines to {}
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        try
          set wName to name of w
          set wPos to position of w
          set wSize to size of w
          set end of resLines to (name of p) & (character id 31) & wName & (character id 31) & (item 1 of wPos) & (character id 31) & (item 2 of wPos) & (character id 31) & (item 1 of wSize) & (character id 31) & (item 2 of wSize)
        end try
      end repeat
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _list_windows_script():
    """AppleScript liet ke cua so (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines`. AppleScript khong
    phan biet hoa/thuong nen `outLines` == `outlines` (so nhieu cua
    lop `outline` trong System Events) -> loi -10006 "Can't set every
    outline to {}" o ca list_windows va _ui_elements.
    """
    return """
tell application "System Events"
  set resLines to {}
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        try
          set wName to name of w
          set wPos to position of w
          set wSize to size of w
          set end of resLines to (name of p) & (character id 31) & wName & (character id 31) & (item 1 of wPos) & (character id 31) & (item 2 of wPos) & (character id 31) & (item 1 of wSize) & (character id 31) & (item 2 of wSize)
        end try
      end repeat
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _list_windows_script():
    """AppleScript liet ke cua so (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines`. AppleScript khong
    phan biet hoa/thuong nen `outLines` == `outlines` (so nhieu cua
    lop `outline` trong System Events) -> loi -10006 "Can't set every
    outline to {}" o ca list_windows va _ui_elements.
    """
    return """
tell application "System Events"
  set resLines to {}
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        try
          set wName to name of w
          set wPos to position of w
          set wSize to size of w
          set end of resLines to (name of p) & (character id 31) & wName & (character id 31) & (item 1 of wPos) & (character id 31) & (item 2 of wPos) & (character id 31) & (item 1 of wSize) & (character id 31) & (item 2 of wSize)
        end try
      end repeat
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""


def list_windows(config):
    """Liet ke cua so dang mo qua System Events (AppleScript).

    Tra {"windows": [{title, app, x, y, width, height}]}. Chi thay
    cua so cua app co giao dien (background only = false).
    """
    require(config, "input")
    out = _osascript(_list_windows_script(), timeout=30)
    windows = []
    for line in out.splitlines():
        parts = line.split("\x1f")
        if len(parts) != 6:
            continue
        try:
            x, y, w, h = (int(float(v)) for v in parts[2:6])
        except ValueError:
            continue
        windows.append({"app": parts[0], "title": parts[1],
                        "x": x, "y": y, "width": w, "height": h})
    return {"windows": windows}



def screenshot(config):
    """Chup man hinh chinh (PNG base64). Can quyen Screen Recording."""
    _check_lock_capture()
    require(config, "input")
    path = _screencapture_png()
    try:
        return _image_result_png(path, "screenshot")
    finally:
        os.unlink(path)


def screen_preview(config, region: list = None, scale: float = 0.5, jpeg_quality: int = 58):
    """Chup man hinh roi thu nho / cat vung (PNG base64).

    Khac ban Windows: tra PNG thay vi JPEG (khong co PIL tren macOS
    chuan); region cat chinh xac bang pixel (khong cat giua nhu sips).
    scale lam tron kich thuoc. jpeg_quality khong dung tren macOS."""
    _check_lock_capture()
    require(config, "input")
    path = _screencapture_png()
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
    path = _screencapture_png()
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
    path = _screencapture_png()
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
    """Chup man hinh (co thu nho ve max_width bang `sips`).

    Khac ban Windows: khong ve chu thich len anh (annotate bi bo qua,
    khong co PIL); window_title cung chi de tuong thich — macOS luon
    chup toan man hinh chinh."""
    _check_lock_capture()
    require(config, "input")
    path = _screencapture_png()
    try:
        width, height = _png_size(path)
        if max_width and width > int(max_width):
            out_path = path + ".small.png"
            rc, _o, _e = _run(["sips", "-Z", str(int(max_width)),
                               path, "--out", out_path], timeout=30)
            if rc == 0 and os.path.exists(out_path):
                try:
                    return _image_result_png(out_path, "snapshot")
                finally:
                    os.unlink(out_path)
        return _image_result_png(path, "snapshot")
    finally:
        os.unlink(path)

# ---------- Chuot / ban phim (CoreGraphics, can Accessibility) ----------

def _mouse_button_types(button):
    """Map ten nut -> (down_type, up_type, drag_type, cg_button)."""
    b = (button or "left").lower()
    if b == "right":
        return _CG_RIGHT_DOWN, _CG_RIGHT_UP, _CG_RIGHT_DRAGGED, _CG_MOUSE_RIGHT
    if b in ("middle", "center"):
        return _CG_OTHER_DOWN, _CG_OTHER_UP, _CG_OTHER_DRAGGED, _CG_MOUSE_CENTER
    return _CG_LEFT_DOWN, _CG_LEFT_UP, _CG_LEFT_DRAGGED, _CG_MOUSE_LEFT


def mouse_move(config, x: int, y: int):
    require(config, "input")
    _cg_post_mouse(_CG_MOUSE_MOVED, int(x), int(y))
    return {"ok": True, "x": int(x), "y": int(y)}


def mouse_click(config, x: int = None, y: int = None, button: str = "left", clicks: int = 1):
    require(config, "input")
    if x is not None and y is not None:
        _cg_post_mouse(_CG_MOUSE_MOVED, int(x), int(y))
    down_t, up_t, _drag, cg_button = _mouse_button_types(button)
    for i in range(max(1, int(clicks))):
        _cg_post_mouse(down_t, x if x is not None else 0,
                       y if y is not None else 0, cg_button, click_state=i + 1)
        _cg_post_mouse(up_t, x if x is not None else 0,
                       y if y is not None else 0, cg_button, click_state=i + 1)
        if i + 1 < int(clicks):
            time.sleep(0.05)
    return {"ok": True, "x": x, "y": y, "button": button, "clicks": int(clicks)}


def mouse_drag(config, from_x: int, from_y: int, to_x: int, to_y: int, duration_seconds: float = 0.5, button: str = "left"):
    require(config, "input")
    down_t, up_t, drag_t, cg_button = _mouse_button_types(button)
    _cg_post_mouse(_CG_MOUSE_MOVED, int(from_x), int(from_y))
    _cg_post_mouse(down_t, int(from_x), int(from_y), cg_button)
    steps = max(2, int(float(duration_seconds) / 0.02))
    for i in range(1, steps + 1):
        x = int(from_x) + (int(to_x) - int(from_x)) * i // steps
        y = int(from_y) + (int(to_y) - int(from_y)) * i // steps
        _cg_post_mouse(drag_t, x, y, cg_button)
        time.sleep(float(duration_seconds) / steps)
    _cg_post_mouse(up_t, int(to_x), int(to_y), cg_button)
    return {"ok": True}


def mouse_path(config, points: list, total_duration_seconds: float = 1.0, button: str = "left"):
    """Di chuot qua cac diem. button="left" (mac dinh, giong Windows)
    thi giu nut trai trong luc di; button="none" thi chi di khong."""
    require(config, "input")
    if not points or len(points) < 2:
        raise invalid_args("points phai co it nhat 2 diem [x, y]")
    hold = (button or "left").lower() != "none"
    down_t, up_t, drag_t, cg_button = _mouse_button_types(button)
    start = points[0]
    _cg_post_mouse(_CG_MOUSE_MOVED, int(start[0]), int(start[1]))
    if hold:
        _cg_post_mouse(down_t, int(start[0]), int(start[1]), cg_button)
    total = max(0.05, float(total_duration_seconds))
    per = total / (len(points) - 1)
    for pt in points[1:]:
        _cg_post_mouse(drag_t if hold else _CG_MOUSE_MOVED,
                       int(pt[0]), int(pt[1]), cg_button)
        time.sleep(per)
    if hold:
        last = points[-1]
        _cg_post_mouse(up_t, int(last[0]), int(last[1]), cg_button)
    return {"ok": True, "points": len(points)}


def mouse_scroll(config, clicks: int):
    require(config, "input")
    _cg_scroll(int(clicks))
    return {"ok": True, "clicks": int(clicks)}


def keyboard_type(config, text: str, interval_seconds: float = 0.005):
    """Go chuoi ky tu (Unicode) bang CGEvent. Ky tu dac biet:
    \\n -> Return, \\t -> Tab."""
    require(config, "input")
    for ch in str(text):
        if ch == "\n":
            _cg_key(_KEYCODES["return"], True)
            _cg_key(_KEYCODES["return"], False)
        elif ch == "\t":
            _cg_key(_KEYCODES["tab"], True)
            _cg_key(_KEYCODES["tab"], False)
        else:
            _cg_type_char(ch)
        if interval_seconds:
            time.sleep(float(interval_seconds))
    return {"ok": True, "chars": len(str(text))}


def keyboard_hotkey(config, keys: list):
    """Nhan to hop phim: ["command", "s"], ["ctrl", "shift", "esc"].
    Ten phim: command/cmd, option/alt, control/ctrl, shift + phim
    thuong (a-z, 0-9, return, tab, space, escape, mui ten, f1-f12...).
    Luu y macOS: "command" la phim Cmd, "ctrl" la phim Control."""
    require(config, "input")
    parts = [str(k).strip().lower() for k in (keys or []) if str(k).strip()]
    if not parts:
        raise invalid_args("keys rong, vi du: ['command', 's']")
    flags = 0
    for p in parts[:-1]:
        if p not in _MODIFIER_FLAGS:
            raise invalid_args(f"modifier khong biet: {p!r}")
        flags |= _MODIFIER_FLAGS[p]
    main = parts[-1]
    if main in _MODIFIER_FLAGS:
        # Chi nhan 1 phim modifier (vd ["command"]).
        code = _KEYCODES[main]
        _cg_key(code, True)
        _cg_key(code, False)
        return {"ok": True, "keys": parts}
    if main not in _KEYCODES:
        raise invalid_args(f"phim khong biet: {main!r}")
    code = _KEYCODES[main]
    _cg_key(code, True, flags)
    _cg_key(code, False, flags)
    return {"ok": True, "keys": parts}


def send_keys(config, keys: str):
    """Gui to hop phim dang chu: "command+s", "ctrl+shift+esc", "enter".
    Giong ban Windows (tach bang "+"), chi khac: tren macOS "command"
    la phim Cmd, "ctrl" la phim Control."""
    require(config, "input")
    parts = [p.strip().lower() for p in str(keys).split("+") if p.strip()]
    if not parts:
        raise invalid_args("keys rong, vi du hop le: 'command+s'")
    keyboard_hotkey(config, parts)
    return {"ok": True, "keys": parts}


def scroll_at(config, x: int, y: int, clicks: int):
    require(config, "input")
    _cg_post_mouse(_CG_MOUSE_MOVED, int(x), int(y))
    _cg_scroll(int(clicks))
    return {"ok": True}


# ---------- Cua so (AppleScript / open) ----------

def _find_window_applescript(title_contains):
    """Tra ten process cua cua so dau tien co ten chua title_contains,
    hoac None."""
    q = _applescript_quote(title_contains)
    script = f"""
tell application "System Events"
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        if name of w contains "{q}" then return name of p
      end repeat
    end try
  end repeat
  return ""
end tell
"""
    out = _osascript(script, timeout=30)
    return out or None


def focus_window(config, title_contains: str):
    require(config, "input")
    q = _applescript_quote(title_contains)
    script = f"""
tell application "System Events"
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        if name of w contains "{q}" then
          set frontmost of p to true
          perform action "AXRaise" of w
          return "ok"
        end if
      end repeat
    end try
  end repeat
  return "not found"
end tell
"""
    out = _osascript(script, timeout=30)
    if out != "ok":
        raise MangoError("WINDOW_NOT_FOUND",
                         f"Khong tim thay cua so chua '{title_contains}'.",
                         retryable=True)
    return {"ok": True, "title_contains": title_contains}


def wait_for_window(config, title_contains: str, timeout_seconds: float = 10.0, must_be_active: bool = False):
    require(config, "input")
    deadline = time.time() + float(timeout_seconds)
    while True:
        app = _find_window_applescript(title_contains)
        if app:
            return {"found": True, "app": app, "title_contains": title_contains}
        if time.time() >= deadline:
            return {"found": False, "title_contains": title_contains}
        time.sleep(0.5)


def close_window(config, title_contains: str):
    """Dong cua so: dua len truoc roi Cmd+W (best-effort, tuy app)."""
    require(config, "input")
    focus_window(config, title_contains)
    _cg_key(_KEYCODES["w"], True, _FLAG_COMMAND)
    _cg_key(_KEYCODES["w"], False, _FLAG_COMMAND)
    return {"ok": True, "title_contains": title_contains}


def set_window_state(config, title_contains: str, state: str = None,
                     x: int = None, y: int = None, width: int = None, height: int = None):
    """Doi trang thai cua so: minimized / maximized / restored /
    fullscreen, hoac doi vi tri/kich thuoc (x, y, width, height)."""
    require(config, "input")
    q = _applescript_quote(title_contains)
    actions = []
    st = (state or "").lower()
    if st == "minimized":
        actions.append("set minimized of w to true")
    elif st == "maximized":
        actions.append("set zoomed of w to true")
    elif st == "restored":
        actions.append("set minimized of w to false")
        actions.append("set zoomed of w to false")
    elif st == "fullscreen":
        actions.append('set value of attribute "AXFullScreen" of w to true')
    elif st:
        raise invalid_args(f"state khong biet: {state!r} (minimized/maximized/restored/fullscreen)")
    if x is not None and y is not None:
        actions.append(f"set position of w to {{{int(x)}, {int(y)}}}")
    if width is not None and height is not None:
        actions.append(f"set size of w to {{{int(width)}, {int(height)}}}")
    if not actions:
        raise invalid_args("Can state, hoac x/y/width/height.")
    body = "\n          ".join(actions)
    script = f"""
tell application "System Events"
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        if name of w contains "{q}" then
          {body}
          return "ok"
        end if
      end repeat
    end try
  end repeat
  return "not found"
end tell
"""
    out = _osascript(script, timeout=30)
    if out != "ok":
        raise MangoError("WINDOW_NOT_FOUND",
                         f"Khong tim thay cua so chua '{title_contains}'.",
                         retryable=True)
    return {"ok": True, "title_contains": title_contains, "state": state}


def open_path(config, path: str):
    """Mo file/thu muc/ung dung bang `open` mac dinh cua macOS."""
    require(config, "input")
    rc, _out, err = _run(["open", path], timeout=15)
    if rc != 0:
        raise MangoError("OPEN_FAILED", f"Khong mo duoc '{path}': " + err.strip()[:200],
                         retryable=False)
    return {"ok": True, "path": path}


def activate_or_launch(config, title_contains: str, executable: str,
                       args: list = None):
    """Neu da co cua so chua title_contains thi dua len truoc, neu
    chua thi mo ung dung executable."""
    require(config, "input")
    if _find_window_applescript(title_contains):
        return focus_window(config, title_contains)
    return launch_application(config, executable, args=args)


# ---------- Clipboard ----------

def clipboard_get_text(config):
    require(config, "clipboard")
    rc, out, _err = _run(["pbpaste"], timeout=10)
    if rc != 0:
        raise MangoError("CLIPBOARD_FAILED", "Khong doc duoc clipboard (pbpaste loi).",
                         retryable=False)
    return {"text": out}


def clipboard_set_text(config, text: str):
    require(config, "clipboard")
    rc, _out, err = _run(["pbcopy"], timeout=10, input_text=str(text))
    if rc != 0:
        raise MangoError("CLIPBOARD_FAILED", "Khong ghi duoc clipboard (pbcopy loi): "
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
    (giong ban Windows). Ten app macOS (vd "Safari", "TextEdit") duoc mo
    bang `open -a`; duong dan thuc thi (/Applications/.../Contents/...)
    duoc chay truc tiep."""
    name = Path(executable).name.lower()
    base = name[:-4] if name.endswith(".app") else name
    if base in config.launch_allowlist() or name in config.launch_allowlist():
        require(config, "input")
        gate = "allowlist"
    else:
        require(config, "admin")
        gate = "admin"
    if os.path.exists(executable) and not executable.endswith(".app"):
        proc = subprocess.Popen([executable] + list(args or []), cwd=cwd)
        return {"ok": True, "pid": proc.pid, "gate": gate}
    argv = ["open", "-a", executable]
    if args:
        argv += ["--args"] + [str(a) for a in args]
    rc, _out, err = _run(argv, timeout=15)
    if rc != 0:
        raise MangoError("LAUNCH_FAILED",
                         f"Khong mo duoc '{executable}': " + err.strip()[:200],
                         retryable=False)
    return {"ok": True, "pid": None, "gate": gate,
            "note": "Mo bang `open -a` nen khong co PID de tra ve."}


def run_command(config, command: str, timeout_seconds: int = 60, shell: str = "zsh"):
    """Chay lenh shell (cong quyen admin). Mac dinh shell zsh (macOS);
    shell "powershell" dung `pwsh` neu may da cai, neu khong thi bao
    loi ro rang (khuyen dung zsh/bash)."""
    require(config, "admin")
    sh = (shell or "zsh").lower()
    if sh in ("zsh", "bash", "sh"):
        argv = [f"/bin/{sh}", "-c", command]
    elif sh in ("powershell", "pwsh"):
        if shutil.which("pwsh") is None:
            raise platform_unsupported(
                "PowerShell (pwsh) chua cai tren may Mac nay",
                "Cai bang 'brew install --cask powershell', hoac dung "
                "run_command voi shell='zsh'/'bash'.")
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
    """PowerShell khong co san tren macOS (chi Windows). Dung
    run_command voi shell='zsh'/'bash'; neu may da cai pwsh thi dung
    run_command voi shell='powershell'."""
    raise platform_unsupported(
        "PowerShell chi co tren Windows",
        "Dung run_command voi shell='zsh' hoac 'bash'. Neu may da cai "
        "pwsh (brew install --cask powershell) thi dung run_command "
        "voi shell='powershell'.")


# ---------- OCR (neu may da cai tesseract) ----------

def _ocr_png(path, tsv=False):
    """Chay tesseract tren file PNG. Tra text (hoac bang TSV neu
    tsv=True). Chua cai tesseract -> PLATFORM_UNSUPPORTED + huong dan."""
    if shutil.which("tesseract") is None:
        raise platform_unsupported(
            "OCR can tesseract (chua cai tren may Mac nay)",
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
    path = _screencapture_png()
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
    """Doc chu tren man hinh bang OCR (can tesseract). macOS luon doc
    toan man hinh chinh (window_title chi de tuong thich API)."""
    _check_lock_capture()
    require(config, "input")
    path = _screencapture_png()
    try:
        text = _ocr_png(path)
        return {"window_title": window_title, "text": text.strip(),
                "note": "OCR toan man hinh (macOS khong cat rieng cua so)."}
    finally:
        os.unlink(path)


# ---------- Thong bao / overlay ----------

def notify_on_screen(config, text: str, seconds: int = 5):
    """Hien thong bao macOS (display notification). seconds khong dung
    duoc — macOS tu an thong bao theo cai dat cua nguoi dung."""
    require(config, "input")
    script = (f'display notification "{_applescript_quote(text)}" '
              f'with title "Mango Client"')
    _osascript(script, timeout=15)
    return {"ok": True, "text": text}


def set_busy_overlay(config, active: bool, message: str = ""):
    """Khong co overlay tren macOS (MangoOverlay.exe chi co tren
    Windows). Tra trang thai tat de Server biet."""
    raise platform_unsupported(
        "Busy overlay chi co tren Windows (MangoOverlay.exe)",
        "Tren macOS dung notify_on_screen de bao cho nguoi ngoi may.")












def set_display_resolution(config, width: int, height: int):
    """Doi do phan giai man hinh chinh bang `displayplacer` (2.2.3).

    macOS khong co API san: can `brew install displayplacer`. Lay id
    man hinh chinh tu `displayplacer list` (block co "main display",
    neu khong thi block dau tien), roi chay
    `displayplacer "id:<id> res:<w>x<h>"`.
    """
    require(config, "admin")
    if not shutil.which("displayplacer"):
        raise platform_unsupported(
            "Doi do phan giai can displayplacer (chua cai)",
            "Cai bang 'brew install displayplacer' roi goi lai. "
            "Hoac dung run_command: displayplacer \"id:<id> res:<w>x<h>\" "
            "(xem displayplacer list).")
    rc, out, err = _run(["displayplacer", "list"], timeout=15)
    if rc != 0:
        raise MangoError("DISPLAYPLACER_FAILED",
                         "Khong doc duoc danh sach man hinh: " + err.strip()[:200],
                         retryable=False)
    display_id = None
    for block in out.split("Persistent screen id:")[1:]:
        did = block.strip().splitlines()[0].strip() if block.strip() else ""
        if not did:
            continue
        if display_id is None:
            display_id = did
        if "main display" in block.lower():
            display_id = did
            break
    if not display_id:
        raise MangoError("DISPLAY_NOT_FOUND",
                         "Khong tim thay id man hinh chinh tu displayplacer list.",
                         retryable=False)
    rc, _o, err = _run(["displayplacer",
                        f"id:{display_id} res:{int(width)}x{int(height)}"],
                       timeout=30)
    if rc != 0:
        raise MangoError("DISPLAYPLACER_FAILED",
                         "Doi do phan giai that bai: " + err.strip()[:300],
                         retryable=False)
    return {"ok": True, "width": int(width), "height": int(height),
            "display_id": display_id}



def _defaults_domain(path: str) -> str:
    """Chuan hoa 'path' kieu Windows thanh domain cua `defaults`.

    Chap nhan: bundle id (com.apple.dock), '-g' / 'NSGlobalDomain',
    duong dan plist tuyet doi (/Library/Preferences/com.apple.X).
    Duong dan Registry Windows (HKCU, HKLM, ...) khong co nghia
    tren macOS -> bao loi ro thay vi doan mo.
    """
    p = (path or "").strip()
    if not p:
        raise invalid_args("path rong (can domain cua defaults, vd com.apple.dock).")
    if p.upper().startswith(("HKCU", "HKLM", "HKCR", "HKU", "HKCC")):
        raise MangoError(
            "REGISTRY_WINDOWS_ONLY",
            f"Duong dan Registry Windows '{p}' khong co tren macOS.",
            retryable=False)
    if p in ("-g", "NSGlobalDomain"):
        return "NSGlobalDomain"
    return p


def registry_get(config, path: str, name: str = None):
    """Doc gia tri bang `defaults read <domain> [key]` (2.2.3).

    Anh xa: path = domain (bundle id, '-g', hoac duong dan plist),
    name = key. Khong co name thi tra toan bo domain (dang text plist).
    """
    require(config, "files_read")
    domain = _defaults_domain(path)
    argv = ["defaults", "read", domain]
    if name:
        argv.append(name)
    rc, out, err = _run(argv, timeout=15)
    if rc != 0:
        raise MangoError("DEFAULTS_NOT_FOUND",
                         f"Khong doc duoc '{domain}'" +
                         (f" key '{name}'" if name else "") + ": " +
                         err.strip()[:200], retryable=False)
    return {"domain": domain, "key": name or "", "value": out.strip(),
            "raw": out.strip()}


def registry_set(config, path: str, name: str, value, reg_type: str = "SZ"):
    """Ghi gia tri bang `defaults write <domain> <key> <type> <value>` (2.2.3).

    Anh xa reg_type Windows -> defaults: SZ/EXPAND_SZ -> -string,
    DWORD/QWORD -> -int, BINARY -> khong ho tro, MULTI_SZ -> -array.
    Gia tri Python bool/int/float/str duoc map tuong ung (-bool/-int/
    -float/-string). Ghi vao /Library/Preferences can sudo -> neu that
    bai vi quyen thi bao ro (dung run_command voi sudo).
    """
    require(config, "files_write")
    if not name:
        raise invalid_args("name rong (can key cua defaults).")
    domain = _defaults_domain(path)
    t = (reg_type or "SZ").upper()
    if isinstance(value, bool):
        flag, val = "-bool", "true" if value else "false"
    elif isinstance(value, int):
        flag, val = "-int", str(value)
    elif isinstance(value, float):
        flag, val = "-float", repr(value)
    elif t in ("DWORD", "QWORD"):
        flag, val = "-int", str(int(value))
    elif t == "MULTI_SZ":
        if not isinstance(value, list):
            raise invalid_args("MULTI_SZ can value la list.")
        flag, val = "-array", None
    elif t == "BINARY":
        raise MangoError("UNSUPPORTED_TYPE",
                         "defaults khong ghi kieu BINARY truc tiep; dung "
                         "run_command voi `defaults write ... -data`.",
                         retryable=False)
    else:
        flag, val = "-string", str(value)
    argv = ["defaults", "write", domain, name, flag]
    if val is not None:
        argv.append(val)
    elif isinstance(value, list):
        argv.extend(str(v) for v in value)
    rc, _o, err = _run(argv, timeout=15)
    if rc != 0:
        raise MangoError("DEFAULTS_WRITE_FAILED",
                         f"Khong ghi duoc '{domain}' key '{name}': " +
                         err.strip()[:200] +
                         " (domain he thong can sudo: dung run_command).",
                         retryable=False)
    return {"ok": True, "domain": domain, "key": name, "type": flag}


# ---------- UI Automation (chi doc duoc, qua System Events) ----------


def _ui_elements_script(window_title=None):
    """AppleScript liet ke phan tu UI (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines` (xem _list_windows_script:
    AppleScript khong phan biet hoa/thuong nen `outLines` == `outlines` ->
    loi -10006). Them toa do/kich thuoc (x/y/width/height) cho moi phan tu
    de ui_click/desktop_* click duoc theo tam phan tu.
    """
    if window_title:
        q = _applescript_quote(window_title)
        target = f"""
  set targetWindow to missing value
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        if name of w contains "{q}" then
          set targetWindow to w
          exit repeat
        end if
      end repeat
    end try
    if targetWindow is not missing value then exit repeat
  end repeat
  if targetWindow is missing value then return ""
  set els to entire contents of targetWindow
"""
    else:
        target = """
  set frontApp to name of first process whose frontmost is true
  tell process frontApp
    set els to entire contents of front window
  end tell
"""
    return f"""
tell application "System Events"
{target}
  set resLines to {{}}
  repeat with el in els
    try
      set r to role of el
      set t to ""
      try
        set t to title of el
      end try
      set v to ""
      try
        set v to value of el as string
      end try
      set px to 0
      set py to 0
      set pw to 0
      set ph to 0
      try
        set px to item 1 of position of el
        set py to item 2 of position of el
        set pw to item 1 of size of el
        set ph to item 2 of size of el
      end try
      set end of resLines to r & (character id 31) & t & (character id 31) & v & (character id 31) & px & (character id 31) & py & (character id 31) & pw & (character id 31) & ph
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _ui_elements_script(window_title=None):
    """AppleScript liet ke phan tu UI (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines` (xem _list_windows_script:
    AppleScript khong phan biet hoa/thuong nen `outLines` == `outlines` ->
    loi -10006). Them toa do/kich thuoc (x/y/width/height) cho moi phan tu
    de ui_click/desktop_* click duoc theo tam phan tu.
    """
    if window_title:
        q = _applescript_quote(window_title)
        target = f"""
  set targetWindow to missing value
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        if name of w contains "{q}" then
          set targetWindow to w
          exit repeat
        end if
      end repeat
    end try
    if targetWindow is not missing value then exit repeat
  end repeat
  if targetWindow is missing value then return ""
  set els to entire contents of targetWindow
"""
    else:
        target = """
  set frontApp to name of first process whose frontmost is true
  tell process frontApp
    set els to entire contents of front window
  end tell
"""
    return f"""
tell application "System Events"
{target}
  set resLines to {{}}
  repeat with el in els
    try
      set r to role of el
      set t to ""
      try
        set t to title of el
      end try
      set v to ""
      try
        set v to value of el as string
      end try
      set px to 0
      set py to 0
      set pw to 0
      set ph to 0
      try
        set px to item 1 of position of el
        set py to item 2 of position of el
        set pw to item 1 of size of el
        set ph to item 2 of size of el
      end try
      set end of resLines to r & (character id 31) & t & (character id 31) & v & (character id 31) & px & (character id 31) & py & (character id 31) & pw & (character id 31) & ph
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _ui_elements_script(window_title=None):
    """AppleScript liet ke phan tu UI (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines` (xem _list_windows_script:
    AppleScript khong phan biet hoa/thuong nen `outLines` == `outlines` ->
    loi -10006). Them toa do/kich thuoc (x/y/width/height) cho moi phan tu
    de ui_click/desktop_* click duoc theo tam phan tu.
    """
    if window_title:
        q = _applescript_quote(window_title)
        target = f"""
  set targetWindow to missing value
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        if name of w contains "{q}" then
          set targetWindow to w
          exit repeat
        end if
      end repeat
    end try
    if targetWindow is not missing value then exit repeat
  end repeat
  if targetWindow is missing value then return ""
  set els to entire contents of targetWindow
"""
    else:
        target = """
  set frontApp to name of first process whose frontmost is true
  tell process frontApp
    set els to entire contents of front window
  end tell
"""
    return f"""
tell application "System Events"
{target}
  set resLines to {{}}
  repeat with el in els
    try
      set r to role of el
      set t to ""
      try
        set t to title of el
      end try
      set v to ""
      try
        set v to value of el as string
      end try
      set px to 0
      set py to 0
      set pw to 0
      set ph to 0
      try
        set px to item 1 of position of el
        set py to item 2 of position of el
        set pw to item 1 of size of el
        set ph to item 2 of size of el
      end try
      set end of resLines to r & (character id 31) & t & (character id 31) & v & (character id 31) & px & (character id 31) & py & (character id 31) & pw & (character id 31) & ph
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _ui_elements_script(window_title=None):
    """AppleScript liet ke phan tu UI (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines` (xem _list_windows_script:
    AppleScript khong phan biet hoa/thuong nen `outLines` == `outlines` ->
    loi -10006). Them toa do/kich thuoc (x/y/width/height) cho moi phan tu
    de ui_click/desktop_* click duoc theo tam phan tu.
    """
    if window_title:
        q = _applescript_quote(window_title)
        target = f"""
  set targetWindow to missing value
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        if name of w contains "{q}" then
          set targetWindow to w
          exit repeat
        end if
      end repeat
    end try
    if targetWindow is not missing value then exit repeat
  end repeat
  if targetWindow is missing value then return ""
  set els to entire contents of targetWindow
"""
    else:
        target = """
  set frontApp to name of first process whose frontmost is true
  tell process frontApp
    set els to entire contents of front window
  end tell
"""
    return f"""
tell application "System Events"
{target}
  set resLines to {{}}
  repeat with el in els
    try
      set r to role of el
      set t to ""
      try
        set t to title of el
      end try
      set v to ""
      try
        set v to value of el as string
      end try
      set px to 0
      set py to 0
      set pw to 0
      set ph to 0
      try
        set px to item 1 of position of el
        set py to item 2 of position of el
        set pw to item 1 of size of el
        set ph to item 2 of size of el
      end try
      set end of resLines to r & (character id 31) & t & (character id 31) & v & (character id 31) & px & (character id 31) & py & (character id 31) & pw & (character id 31) & ph
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _ui_elements_script(window_title=None):
    """AppleScript liet ke phan tu UI (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines` (xem _list_windows_script:
    AppleScript khong phan biet hoa/thuong nen `outLines` == `outlines` ->
    loi -10006). Them toa do/kich thuoc (x/y/width/height) cho moi phan tu
    de ui_click/desktop_* click duoc theo tam phan tu.
    """
    if window_title:
        q = _applescript_quote(window_title)
        target = f"""
  set targetWindow to missing value
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        if name of w contains "{q}" then
          set targetWindow to w
          exit repeat
        end if
      end repeat
    end try
    if targetWindow is not missing value then exit repeat
  end repeat
  if targetWindow is missing value then return ""
  set els to entire contents of targetWindow
"""
    else:
        target = """
  set frontApp to name of first process whose frontmost is true
  tell process frontApp
    set els to entire contents of front window
  end tell
"""
    return f"""
tell application "System Events"
{target}
  set resLines to {{}}
  repeat with el in els
    try
      set r to role of el
      set t to ""
      try
        set t to title of el
      end try
      set v to ""
      try
        set v to value of el as string
      end try
      set px to 0
      set py to 0
      set pw to 0
      set ph to 0
      try
        set px to item 1 of position of el
        set py to item 2 of position of el
        set pw to item 1 of size of el
        set ph to item 2 of size of el
      end try
      set end of resLines to r & (character id 31) & t & (character id 31) & v & (character id 31) & px & (character id 31) & py & (character id 31) & pw & (character id 31) & ph
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _ui_elements_script(window_title=None):
    """AppleScript liet ke phan tu UI (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines` (xem _list_windows_script:
    AppleScript khong phan biet hoa/thuong nen `outLines` == `outlines` ->
    loi -10006). Them toa do/kich thuoc (x/y/width/height) cho moi phan tu
    de ui_click/desktop_* click duoc theo tam phan tu.
    """
    if window_title:
        q = _applescript_quote(window_title)
        target = f"""
  set targetWindow to missing value
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        if name of w contains "{q}" then
          set targetWindow to w
          exit repeat
        end if
      end repeat
    end try
    if targetWindow is not missing value then exit repeat
  end repeat
  if targetWindow is missing value then return ""
  set els to entire contents of targetWindow
"""
    else:
        target = """
  set frontApp to name of first process whose frontmost is true
  tell process frontApp
    set els to entire contents of front window
  end tell
"""
    return f"""
tell application "System Events"
{target}
  set resLines to {{}}
  repeat with el in els
    try
      set r to role of el
      set t to ""
      try
        set t to title of el
      end try
      set v to ""
      try
        set v to value of el as string
      end try
      set px to 0
      set py to 0
      set pw to 0
      set ph to 0
      try
        set px to item 1 of position of el
        set py to item 2 of position of el
        set pw to item 1 of size of el
        set ph to item 2 of size of el
      end try
      set end of resLines to r & (character id 31) & t & (character id 31) & v & (character id 31) & px & (character id 31) & py & (character id 31) & pw & (character id 31) & ph
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _ui_elements_script(window_title=None):
    """AppleScript liet ke phan tu UI (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines` (xem _list_windows_script:
    AppleScript khong phan biet hoa/thuong nen `outLines` == `outlines` ->
    loi -10006). Them toa do/kich thuoc (x/y/width/height) cho moi phan tu
    de ui_click/desktop_* click duoc theo tam phan tu.
    """
    if window_title:
        q = _applescript_quote(window_title)
        target = f"""
  set targetWindow to missing value
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        if name of w contains "{q}" then
          set targetWindow to w
          exit repeat
        end if
      end repeat
    end try
    if targetWindow is not missing value then exit repeat
  end repeat
  if targetWindow is missing value then return ""
  set els to entire contents of targetWindow
"""
    else:
        target = """
  set frontApp to name of first process whose frontmost is true
  tell process frontApp
    set els to entire contents of front window
  end tell
"""
    return f"""
tell application "System Events"
{target}
  set resLines to {{}}
  repeat with el in els
    try
      set r to role of el
      set t to ""
      try
        set t to title of el
      end try
      set v to ""
      try
        set v to value of el as string
      end try
      set px to 0
      set py to 0
      set pw to 0
      set ph to 0
      try
        set px to item 1 of position of el
        set py to item 2 of position of el
        set pw to item 1 of size of el
        set ph to item 2 of size of el
      end try
      set end of resLines to r & (character id 31) & t & (character id 31) & v & (character id 31) & px & (character id 31) & py & (character id 31) & pw & (character id 31) & ph
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _ui_elements_script(window_title=None):
    """AppleScript liet ke phan tu UI (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines` (xem _list_windows_script:
    AppleScript khong phan biet hoa/thuong nen `outLines` == `outlines` ->
    loi -10006). Them toa do/kich thuoc (x/y/width/height) cho moi phan tu
    de ui_click/desktop_* click duoc theo tam phan tu.
    """
    if window_title:
        q = _applescript_quote(window_title)
        target = f"""
  set targetWindow to missing value
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        if name of w contains "{q}" then
          set targetWindow to w
          exit repeat
        end if
      end repeat
    end try
    if targetWindow is not missing value then exit repeat
  end repeat
  if targetWindow is missing value then return ""
  set els to entire contents of targetWindow
"""
    else:
        target = """
  set frontApp to name of first process whose frontmost is true
  tell process frontApp
    set els to entire contents of front window
  end tell
"""
    return f"""
tell application "System Events"
{target}
  set resLines to {{}}
  repeat with el in els
    try
      set r to role of el
      set t to ""
      try
        set t to title of el
      end try
      set v to ""
      try
        set v to value of el as string
      end try
      set px to 0
      set py to 0
      set pw to 0
      set ph to 0
      try
        set px to item 1 of position of el
        set py to item 2 of position of el
        set pw to item 1 of size of el
        set ph to item 2 of size of el
      end try
      set end of resLines to r & (character id 31) & t & (character id 31) & v & (character id 31) & px & (character id 31) & py & (character id 31) & pw & (character id 31) & ph
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _ui_elements_script(window_title=None):
    """AppleScript liet ke phan tu UI (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines` (xem _list_windows_script:
    AppleScript khong phan biet hoa/thuong nen `outLines` == `outlines` ->
    loi -10006). Them toa do/kich thuoc (x/y/width/height) cho moi phan tu
    de ui_click/desktop_* click duoc theo tam phan tu.
    """
    if window_title:
        q = _applescript_quote(window_title)
        target = f"""
  set targetWindow to missing value
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        if name of w contains "{q}" then
          set targetWindow to w
          exit repeat
        end if
      end repeat
    end try
    if targetWindow is not missing value then exit repeat
  end repeat
  if targetWindow is missing value then return ""
  set els to entire contents of targetWindow
"""
    else:
        target = """
  set frontApp to name of first process whose frontmost is true
  tell process frontApp
    set els to entire contents of front window
  end tell
"""
    return f"""
tell application "System Events"
{target}
  set resLines to {{}}
  repeat with el in els
    try
      set r to role of el
      set t to ""
      try
        set t to title of el
      end try
      set v to ""
      try
        set v to value of el as string
      end try
      set px to 0
      set py to 0
      set pw to 0
      set ph to 0
      try
        set px to item 1 of position of el
        set py to item 2 of position of el
        set pw to item 1 of size of el
        set ph to item 2 of size of el
      end try
      set end of resLines to r & (character id 31) & t & (character id 31) & v & (character id 31) & px & (character id 31) & py & (character id 31) & pw & (character id 31) & ph
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""



def _ui_elements_script(window_title=None):
    """AppleScript liet ke phan tu UI (thuan, de test).

    2.2.3: doi ten bien `outLines` -> `resLines` (xem _list_windows_script:
    AppleScript khong phan biet hoa/thuong nen `outLines` == `outlines` ->
    loi -10006). Them toa do/kich thuoc (x/y/width/height) cho moi phan tu
    de ui_click/desktop_* click duoc theo tam phan tu.
    """
    if window_title:
        q = _applescript_quote(window_title)
        target = f"""
  set targetWindow to missing value
  repeat with p in (every process whose background only is false)
    try
      repeat with w in (every window of p)
        if name of w contains "{q}" then
          set targetWindow to w
          exit repeat
        end if
      end repeat
    end try
    if targetWindow is not missing value then exit repeat
  end repeat
  if targetWindow is missing value then return ""
  set els to entire contents of targetWindow
"""
    else:
        target = """
  set frontApp to name of first process whose frontmost is true
  tell process frontApp
    set els to entire contents of front window
  end tell
"""
    return f"""
tell application "System Events"
{target}
  set resLines to {{}}
  repeat with el in els
    try
      set r to role of el
      set t to ""
      try
        set t to title of el
      end try
      set v to ""
      try
        set v to value of el as string
      end try
      set px to 0
      set py to 0
      set pw to 0
      set ph to 0
      try
        set px to item 1 of position of el
        set py to item 2 of position of el
        set pw to item 1 of size of el
        set ph to item 2 of size of el
      end try
      set end of resLines to r & (character id 31) & t & (character id 31) & v & (character id 31) & px & (character id 31) & py & (character id 31) & pw & (character id 31) & ph
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return resLines as string
end tell
"""


def _ui_elements(window_title=None, timeout=30):
    """Liet ke phan tu UI cua cua so dang focus (hoac cua so co ten
    window_title) qua System Events. Tra list dict {role, title, value,
    x, y, width, height}. Best-effort: app khong ho tro Accessibility
    thi tra list rong.
    """
    out = _osascript(_ui_elements_script(window_title), timeout=timeout)
    items = []
    for line in out.splitlines():
        parts = line.split("\x1f")
        if len(parts) == 7:
            try:
                x, y, w, h = (int(float(v)) for v in parts[3:7])
            except ValueError:
                x, y, w, h = 0, 0, 0, 0
            items.append({"role": parts[0], "title": parts[1],
                          "value": parts[2], "x": x, "y": y,
                          "width": w, "height": h})
        elif len(parts) == 3:
            items.append({"role": parts[0], "title": parts[1],
                          "value": parts[2], "x": 0, "y": 0,
                          "width": 0, "height": 0})
    return items



def ui_tree(config, window_title: str = None, max_depth: int = 3, max_items: int = 120):
    """Cay UI (dang phang) cua cua so dang focus / cua so chi dinh.
    macOS tra danh sach phang (khong co cap cha-con nhu UIA Windows);
    max_depth khong dung duoc tren macOS."""
    require(config, "input")
    items = _ui_elements(window_title)[:max_items]
    return {"window_title": window_title or "",
            "items": items, "count": len(items),
            "note": "macOS tra danh sach phang (khong co cay cha-con nhu UIA Windows)."}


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



def _ui_find_one(config, name, control_type=None, window_title=None):
    """Tim phan tu UI dau tien khop ten (nhu ui_find); khong thay thi bao loi."""
    res = ui_find(config, name, control_type=control_type,
                  window_title=window_title, max_items=1)
    items = res.get("items", [])
    if not items:
        raise MangoError("ELEMENT_NOT_FOUND",
                         f"Khong tim thay phan tu UI ten '{name}'.",
                         retryable=True)
    return items[0]


def _ui_click_element(config, el):
    """Click tam phan tu (can toa do/kich thuoc, xem _ui_elements)."""
    try:
        x = int(el.get("x", 0) or 0)
        y = int(el.get("y", 0) or 0)
        w = int(el.get("width", 0) or 0)
        h = int(el.get("height", 0) or 0)
    except (TypeError, ValueError):
        raise MangoError("ELEMENT_NO_POSITION",
                         "Phan tu khong co toa do de click.", retryable=False)
    if w <= 0 or h <= 0:
        raise MangoError(
            "ELEMENT_NO_POSITION",
            f"Phan tu '{el.get('title', '')}' khong co kich thuoc "
            "(ung dung khong cho biet vi tri qua Accessibility).",
            retryable=False)
    mouse_click(config, x + w // 2, y + h // 2, "left", 1)
    return {"x": x + w // 2, "y": y + h // 2}



def _ui_find_one(config, name, control_type=None, window_title=None):
    """Tim phan tu UI dau tien khop ten (nhu ui_find); khong thay thi bao loi."""
    res = ui_find(config, name, control_type=control_type,
                  window_title=window_title, max_items=1)
    items = res.get("items", [])
    if not items:
        raise MangoError("ELEMENT_NOT_FOUND",
                         f"Khong tim thay phan tu UI ten '{name}'.",
                         retryable=True)
    return items[0]


def _ui_click_element(config, el):
    """Click tam phan tu (can toa do/kich thuoc, xem _ui_elements)."""
    try:
        x = int(el.get("x", 0) or 0)
        y = int(el.get("y", 0) or 0)
        w = int(el.get("width", 0) or 0)
        h = int(el.get("height", 0) or 0)
    except (TypeError, ValueError):
        raise MangoError("ELEMENT_NO_POSITION",
                         "Phan tu khong co toa do de click.", retryable=False)
    if w <= 0 or h <= 0:
        raise MangoError(
            "ELEMENT_NO_POSITION",
            f"Phan tu '{el.get('title', '')}' khong co kich thuoc "
            "(ung dung khong cho biet vi tri qua Accessibility).",
            retryable=False)
    mouse_click(config, x + w // 2, y + h // 2, "left", 1)
    return {"x": x + w // 2, "y": y + h // 2}



def _ui_find_one(config, name, control_type=None, window_title=None):
    """Tim phan tu UI dau tien khop ten (nhu ui_find); khong thay thi bao loi."""
    res = ui_find(config, name, control_type=control_type,
                  window_title=window_title, max_items=1)
    items = res.get("items", [])
    if not items:
        raise MangoError("ELEMENT_NOT_FOUND",
                         f"Khong tim thay phan tu UI ten '{name}'.",
                         retryable=True)
    return items[0]


def _ui_click_element(config, el):
    """Click tam phan tu (can toa do/kich thuoc, xem _ui_elements)."""
    try:
        x = int(el.get("x", 0) or 0)
        y = int(el.get("y", 0) or 0)
        w = int(el.get("width", 0) or 0)
        h = int(el.get("height", 0) or 0)
    except (TypeError, ValueError):
        raise MangoError("ELEMENT_NO_POSITION",
                         "Phan tu khong co toa do de click.", retryable=False)
    if w <= 0 or h <= 0:
        raise MangoError(
            "ELEMENT_NO_POSITION",
            f"Phan tu '{el.get('title', '')}' khong co kich thuoc "
            "(ung dung khong cho biet vi tri qua Accessibility).",
            retryable=False)
    mouse_click(config, x + w // 2, y + h // 2, "left", 1)
    return {"x": x + w // 2, "y": y + h // 2}



def _ui_find_one(config, name, control_type=None, window_title=None):
    """Tim phan tu UI dau tien khop ten (nhu ui_find); khong thay thi bao loi."""
    res = ui_find(config, name, control_type=control_type,
                  window_title=window_title, max_items=1)
    items = res.get("items", [])
    if not items:
        raise MangoError("ELEMENT_NOT_FOUND",
                         f"Khong tim thay phan tu UI ten '{name}'.",
                         retryable=True)
    return items[0]


def _ui_click_element(config, el):
    """Click tam phan tu (can toa do/kich thuoc, xem _ui_elements)."""
    try:
        x = int(el.get("x", 0) or 0)
        y = int(el.get("y", 0) or 0)
        w = int(el.get("width", 0) or 0)
        h = int(el.get("height", 0) or 0)
    except (TypeError, ValueError):
        raise MangoError("ELEMENT_NO_POSITION",
                         "Phan tu khong co toa do de click.", retryable=False)
    if w <= 0 or h <= 0:
        raise MangoError(
            "ELEMENT_NO_POSITION",
            f"Phan tu '{el.get('title', '')}' khong co kich thuoc "
            "(ung dung khong cho biet vi tri qua Accessibility).",
            retryable=False)
    mouse_click(config, x + w // 2, y + h // 2, "left", 1)
    return {"x": x + w // 2, "y": y + h // 2}



def _ui_find_one(config, name, control_type=None, window_title=None):
    """Tim phan tu UI dau tien khop ten (nhu ui_find); khong thay thi bao loi."""
    res = ui_find(config, name, control_type=control_type,
                  window_title=window_title, max_items=1)
    items = res.get("items", [])
    if not items:
        raise MangoError("ELEMENT_NOT_FOUND",
                         f"Khong tim thay phan tu UI ten '{name}'.",
                         retryable=True)
    return items[0]


def _ui_click_element(config, el):
    """Click tam phan tu (can toa do/kich thuoc, xem _ui_elements)."""
    try:
        x = int(el.get("x", 0) or 0)
        y = int(el.get("y", 0) or 0)
        w = int(el.get("width", 0) or 0)
        h = int(el.get("height", 0) or 0)
    except (TypeError, ValueError):
        raise MangoError("ELEMENT_NO_POSITION",
                         "Phan tu khong co toa do de click.", retryable=False)
    if w <= 0 or h <= 0:
        raise MangoError(
            "ELEMENT_NO_POSITION",
            f"Phan tu '{el.get('title', '')}' khong co kich thuoc "
            "(ung dung khong cho biet vi tri qua Accessibility).",
            retryable=False)
    mouse_click(config, x + w // 2, y + h // 2, "left", 1)
    return {"x": x + w // 2, "y": y + h // 2}



def _ui_find_one(config, name, control_type=None, window_title=None):
    """Tim phan tu UI dau tien khop ten (nhu ui_find); khong thay thi bao loi."""
    res = ui_find(config, name, control_type=control_type,
                  window_title=window_title, max_items=1)
    items = res.get("items", [])
    if not items:
        raise MangoError("ELEMENT_NOT_FOUND",
                         f"Khong tim thay phan tu UI ten '{name}'.",
                         retryable=True)
    return items[0]


def _ui_click_element(config, el):
    """Click tam phan tu (can toa do/kich thuoc, xem _ui_elements)."""
    try:
        x = int(el.get("x", 0) or 0)
        y = int(el.get("y", 0) or 0)
        w = int(el.get("width", 0) or 0)
        h = int(el.get("height", 0) or 0)
    except (TypeError, ValueError):
        raise MangoError("ELEMENT_NO_POSITION",
                         "Phan tu khong co toa do de click.", retryable=False)
    if w <= 0 or h <= 0:
        raise MangoError(
            "ELEMENT_NO_POSITION",
            f"Phan tu '{el.get('title', '')}' khong co kich thuoc "
            "(ung dung khong cho biet vi tri qua Accessibility).",
            retryable=False)
    mouse_click(config, x + w // 2, y + h // 2, "left", 1)
    return {"x": x + w // 2, "y": y + h // 2}



def _ui_find_one(config, name, control_type=None, window_title=None):
    """Tim phan tu UI dau tien khop ten (nhu ui_find); khong thay thi bao loi."""
    res = ui_find(config, name, control_type=control_type,
                  window_title=window_title, max_items=1)
    items = res.get("items", [])
    if not items:
        raise MangoError("ELEMENT_NOT_FOUND",
                         f"Khong tim thay phan tu UI ten '{name}'.",
                         retryable=True)
    return items[0]


def _ui_click_element(config, el):
    """Click tam phan tu (can toa do/kich thuoc, xem _ui_elements)."""
    try:
        x = int(el.get("x", 0) or 0)
        y = int(el.get("y", 0) or 0)
        w = int(el.get("width", 0) or 0)
        h = int(el.get("height", 0) or 0)
    except (TypeError, ValueError):
        raise MangoError("ELEMENT_NO_POSITION",
                         "Phan tu khong co toa do de click.", retryable=False)
    if w <= 0 or h <= 0:
        raise MangoError(
            "ELEMENT_NO_POSITION",
            f"Phan tu '{el.get('title', '')}' khong co kich thuoc "
            "(ung dung khong cho biet vi tri qua Accessibility).",
            retryable=False)
    mouse_click(config, x + w // 2, y + h // 2, "left", 1)
    return {"x": x + w // 2, "y": y + h // 2}



def _ui_find_one(config, name, control_type=None, window_title=None):
    """Tim phan tu UI dau tien khop ten (nhu ui_find); khong thay thi bao loi."""
    res = ui_find(config, name, control_type=control_type,
                  window_title=window_title, max_items=1)
    items = res.get("items", [])
    if not items:
        raise MangoError("ELEMENT_NOT_FOUND",
                         f"Khong tim thay phan tu UI ten '{name}'.",
                         retryable=True)
    return items[0]


def _ui_click_element(config, el):
    """Click tam phan tu (can toa do/kich thuoc, xem _ui_elements)."""
    try:
        x = int(el.get("x", 0) or 0)
        y = int(el.get("y", 0) or 0)
        w = int(el.get("width", 0) or 0)
        h = int(el.get("height", 0) or 0)
    except (TypeError, ValueError):
        raise MangoError("ELEMENT_NO_POSITION",
                         "Phan tu khong co toa do de click.", retryable=False)
    if w <= 0 or h <= 0:
        raise MangoError(
            "ELEMENT_NO_POSITION",
            f"Phan tu '{el.get('title', '')}' khong co kich thuoc "
            "(ung dung khong cho biet vi tri qua Accessibility).",
            retryable=False)
    mouse_click(config, x + w // 2, y + h // 2, "left", 1)
    return {"x": x + w // 2, "y": y + h // 2}



def _ui_find_one(config, name, control_type=None, window_title=None):
    """Tim phan tu UI dau tien khop ten (nhu ui_find); khong thay thi bao loi."""
    res = ui_find(config, name, control_type=control_type,
                  window_title=window_title, max_items=1)
    items = res.get("items", [])
    if not items:
        raise MangoError("ELEMENT_NOT_FOUND",
                         f"Khong tim thay phan tu UI ten '{name}'.",
                         retryable=True)
    return items[0]


def _ui_click_element(config, el):
    """Click tam phan tu (can toa do/kich thuoc, xem _ui_elements)."""
    try:
        x = int(el.get("x", 0) or 0)
        y = int(el.get("y", 0) or 0)
        w = int(el.get("width", 0) or 0)
        h = int(el.get("height", 0) or 0)
    except (TypeError, ValueError):
        raise MangoError("ELEMENT_NO_POSITION",
                         "Phan tu khong co toa do de click.", retryable=False)
    if w <= 0 or h <= 0:
        raise MangoError(
            "ELEMENT_NO_POSITION",
            f"Phan tu '{el.get('title', '')}' khong co kich thuoc "
            "(ung dung khong cho biet vi tri qua Accessibility).",
            retryable=False)
    mouse_click(config, x + w // 2, y + h // 2, "left", 1)
    return {"x": x + w // 2, "y": y + h // 2}



def _ui_find_one(config, name, control_type=None, window_title=None):
    """Tim phan tu UI dau tien khop ten (nhu ui_find); khong thay thi bao loi."""
    res = ui_find(config, name, control_type=control_type,
                  window_title=window_title, max_items=1)
    items = res.get("items", [])
    if not items:
        raise MangoError("ELEMENT_NOT_FOUND",
                         f"Khong tim thay phan tu UI ten '{name}'.",
                         retryable=True)
    return items[0]


def _ui_click_element(config, el):
    """Click tam phan tu (can toa do/kich thuoc, xem _ui_elements)."""
    try:
        x = int(el.get("x", 0) or 0)
        y = int(el.get("y", 0) or 0)
        w = int(el.get("width", 0) or 0)
        h = int(el.get("height", 0) or 0)
    except (TypeError, ValueError):
        raise MangoError("ELEMENT_NO_POSITION",
                         "Phan tu khong co toa do de click.", retryable=False)
    if w <= 0 or h <= 0:
        raise MangoError(
            "ELEMENT_NO_POSITION",
            f"Phan tu '{el.get('title', '')}' khong co kich thuoc "
            "(ung dung khong cho biet vi tri qua Accessibility).",
            retryable=False)
    mouse_click(config, x + w // 2, y + h // 2, "left", 1)
    return {"x": x + w // 2, "y": y + h // 2}


def ui_click(config, name: str, control_type: str = None, window_title: str = None):
    """Click phan tu UI theo ten (2.2.3: that, qua Accessibility + mouse_click).

    Tim phan tu bang ui_find roi click tam cua no. Can quyen Accessibility
    cho Python (xem README-macOS.md); app khong ho tro Accessibility thi
    phan tu khong co toa do -> bao ELEMENT_NO_POSITION.
    """
    require(config, "input")
    el = _ui_find_one(config, name, control_type, window_title)
    pos = _ui_click_element(config, el)
    return {"ok": True, "name": name, "element": el, **pos}


def ui_set_text(config, name: str, text: str, control_type: str = None,
                window_title: str = None):
    """Nhap chu vao phan tu UI theo ten (2.2.3: click, chon het, roi go)."""
    require(config, "input")
    el = _ui_find_one(config, name, control_type, window_title)
    pos = _ui_click_element(config, el)
    keyboard_hotkey(config, ["command", "a"])
    keyboard_type(config, text)
    return {"ok": True, "name": name, "element": el, **pos}


def ui_get_text(config, name: str, control_type: str = None, window_title: str = None):
    """Doc chu (title/value) cua phan tu UI theo ten (2.2.3: that)."""
    require(config, "input")
    el = _ui_find_one(config, name, control_type, window_title)
    return {"ok": True, "name": name, "title": el.get("title", ""),
            "value": el.get("value", ""), "role": el.get("role", ""),
            "element": el}


def find_controls(config, window_title: str, text_contains: str = None,
                  max_items: int = 50):
    """Liet ke phan tu UI cua cua so (2.2.3).

    Khac ban Windows: macOS khong co Win32 handle nen tra mo ta phan tu
    {role, title, value, x, y, width, height} thay vi handle; dung
    ui_click / ui_find + mouse_click de thao tac thay cho click_control.
    """
    require(config, "input")
    needle = (text_contains or "").strip().lower()
    out = []
    for el in _ui_elements(window_title):
        if needle and needle not in (
                (el.get("title", "") or "") + " " +
                (el.get("value", "") or "")).lower():
            continue
        out.append(el)
        if len(out) >= max_items:
            break
    return {"controls": out, "count": len(out), "window_title": window_title}


def click_control(config, handle: int):
    raise platform_unsupported(
        "click_control (Win32 handle) chi co tren Windows",
        "Tren macOS khong co handle cua so; dung mouse_click theo toa do.")


def set_control_text(config, handle: int, text: str):
    raise platform_unsupported(
        "set_control_text (Win32 handle) chi co tren Windows",
        "Tren macOS dung mouse_click vao o nhap roi keyboard_type.")


def get_control_text(config, handle: int):
    raise platform_unsupported(
        "get_control_text (Win32 handle) chi co tren Windows",
        "Tren macOS dung ui_find (tra title + value cua phan tu khop).")


def click_label(config, label: int):
    raise platform_unsupported(
        "click_label (nhan overlay cua Windows) chi co tren Windows",
        "Tren macOS dung snapshot + mouse_click theo toa do.")


def multi_click(config, labels: list, press_ctrl: bool = True):
    raise platform_unsupported(
        "multi_click (nhan overlay cua Windows) chi co tren Windows",
        "Tren macOS dung mouse_click tung diem (giu Cmd neu can: "
        "keyboard_hotkey ['command'] truoc moi click).")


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


# ---------- 
# ---------- desktop_* : that tren macOS (2.2.3, xem desktop_mac.py) ----------
# Cac ham desktop_* o module rieng de core.py khoi phinh to; import vao
# day de chung co mat trong namespace core (DirectEngine lay bang dir()).
from .desktop_mac import (  # noqa: F401  (exported as core tools)
    desktop_status, desktop_snapshot, desktop_find, desktop_get,
    desktop_click, desktop_double_click, desktop_right_click,
    desktop_type, desktop_set_value, desktop_clear, desktop_select,
    desktop_toggle, desktop_scroll, desktop_press, desktop_launch,
    desktop_list_apps, desktop_list_windows, desktop_focus_window,
    desktop_wait, desktop_clipboard_get, desktop_clipboard_set,
)

