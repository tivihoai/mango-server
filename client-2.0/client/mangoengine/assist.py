"""Mango Assist 2.3.0 — background / guide / dry-run / frame-diff stream /
instant command / batch / safety gate / latency (khong voice).

Y tuong lay cam hung tu cac tro ly desktop hien dai (chi lay khai niem,
khong sao chep code ben ngoai). Cung mot file cho Windows/macOS/Linux;
phan rieng cua tung nen tang nam o cac ham adapter ben duoi:

- Windows: UI Automation (Invoke/Toggle/Value/Scroll pattern) — khong
  di con tro khi pattern dung duoc; overlay MangoOverlay.exe ve marker
  qua overlay_state.json (truong "marker").
- macOS: Accessibility qua System Events (AXPress / set value). App
  khong ho tro AX thi bao ro, chi fallback Drive khi allow_fallback.
- Linux: AT-SPI (gi.repository.Atspi) neu co; khong co thi bao gioi
  han ro rang, fallback xdotool (Drive) chi khi allow_fallback=true.
  Wayland: xdotool chi dieu khien duoc app XWayland.

Che do (mode) phien lam viec: drive (mac dinh, nhu cu) / background /
guide (chi chi, khong bao gio thao tac) / dry_run (chi xem truoc).
Safety gate: hanh dong gui/xoa/thanh toan/credential phai xac nhan
2 buoc (token dung 1 lan, het han 120s) truoc khi chay that.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import platform
import re
import secrets
import subprocess
import sys
import threading
import time
import unicodedata

from .errors import MangoError, invalid_args

ASSIST_VERSION = "2.3.3"
MODES = ("drive", "background", "guide", "dry_run")
ACTIONS = ("click", "toggle", "type", "set_value", "scroll", "press",
           "open", "focus", "wait", "select")

_lock = threading.Lock()
_state = {
    "mode": "drive",
    "stopped": False,
    "stop_reason": "",
    "marker": None,
    "pending": {},          # token -> {action, expires, continuation}
    "streams": {},          # id -> stream dict
    "latency": [],          # ring buffer ban ghi latency
    "last_cursor": None,
}

# Tool cu bi chan theo mode (enforce o DirectEngine/GUI agent).
_POINTER_TOOLS = {
    "mouse_move", "mouse_click", "mouse_drag", "mouse_path",
    "mouse_scroll", "keyboard_type", "keyboard_hotkey", "send_keys",
    "scroll_at", "input_sequence", "desktop_click",
    "desktop_double_click", "desktop_right_click", "desktop_type",
    "desktop_press", "desktop_scroll", "click_label", "multi_click",
    "click_control", "set_control_text", "ui_click", "ui_set_text",
    "desktop_set_value", "desktop_clear", "desktop_select",
    "desktop_toggle", "set_control_text",
}
_MUTATING_TOOLS = _POINTER_TOOLS | {
    "clipboard_set_text", "desktop_clipboard_set", "close_window",
    "set_window_state", "open_path", "launch_application",
    "desktop_launch", "activate_or_launch", "focus_window",
    "desktop_focus_window", "run_workflow", "run_saved_workflow",
    "write_text_file", "copy_file", "move_file", "delete_file",
    "run_command", "powershell", "kill_process", "terminate_process",
}
_ASSIST_ALWAYS = {
    "assist_status", "assist_mode_set", "assist_stop", "guide_marker",
    "dry_run_action", "screen_stream_start", "screen_stream_poll",
    "screen_stream_stop", "latency_metrics",
}

_RISK_PATTERNS = [
    ("send", r"\b(send|submit|gui|gửi|dang|đăng|post)\b"),
    ("delete", r"\b(delete|remove|erase|xoa|xóa|huy|hủy|discard)\b"),
    ("pay", r"\b(pay|payment|checkout|purchase|buy|thanh toan|thanh toán|mua|chuyen khoan|chuyển khoản|transfer)\b"),
    ("credential", r"\b(password|passwd|credential|otp|secret|token|mat khau|mật khẩu|dang nhap|đăng nhập|login|sign in)\b"),
]


def _now_ms():
    return int(time.time() * 1000)


def _platform():
    return {"Windows": "windows", "Darwin": "macos"}.get(
        platform.system(), "linux")


def _core():
    from . import core
    return core


def _require_input(config):
    try:
        _core().require(config, "input")
    except AttributeError:
        pass


def _strip_accents(text):
    text = unicodedata.normalize("NFD", str(text or ""))
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return text.replace("đ", "d").replace("Đ", "D")


def risk_of(action):
    """Phan loai rui ro cua 1 hanh dong (dict). Tra list ten rui ro."""
    hay = " ".join(str(action.get(k, "")) for k in
                   ("action", "name", "label", "window_title", "app",
                    "command", "text_label"))
    hay = _strip_accents(hay).lower()
    risks = [name for name, pat in _RISK_PATTERNS
             if re.search(_strip_accents(pat), hay)]
    if action.get("is_password"):
        risks.append("credential")
    if str(action.get("action", "")).lower() in ("delete",):
        risks.append("delete")
    return sorted(set(risks))


def _redact(action):
    out = dict(action or {})
    if out.get("is_password") or "credential" in risk_of(out):
        if "text" in out:
            out["text"] = "***"
        if "value" in out:
            out["value"] = "***"
    return out


# ---------------- mode / stop / takeover ----------------

def current_mode():
    return _state["mode"]


def enforce_legacy(tool):
    """Chan tool cu khi mode khong cho phep. Goi tu dispatcher."""
    if tool in _ASSIST_ALWAYS:
        return
    if _state["stopped"] and tool in _MUTATING_TOOLS:
        raise MangoError(
            "ASSIST_STOPPED",
            "Assist da dung (Esc/stop). Goi assist_mode_set de bat lai.",
            detail=_state["stop_reason"], retryable=False)
    mode = _state["mode"]
    if mode in ("guide", "dry_run") and tool in _MUTATING_TOOLS:
        raise MangoError(
            "MODE_ENFORCED",
            f"Mode {mode}: chi chi/xem truoc, khong thao tac. "
            f"Tool {tool} bi chan; dung guide_marker/dry_run_action "
            "hoac doi mode bang assist_mode_set.",
            retryable=False)
    if mode == "background" and tool in _POINTER_TOOLS:
        raise MangoError(
            "MODE_ENFORCED",
            f"Mode background: tool {tool} dung con tro/ban phim vat ly "
            "nen bi chan; dung background_action (UIA/AX/AT-SPI).",
            retryable=False)


def _esc_pressed():
    if _platform() != "windows":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000)
    except Exception:
        return False


def _cursor_pos():
    plat = _platform()
    try:
        if plat == "windows":
            import ctypes
            from ctypes import wintypes
            pt = wintypes.POINT()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
            return (pt.x, pt.y)
        if plat == "linux":
            out = subprocess.run(["xdotool", "getmouselocation"],
                                 capture_output=True, text=True, timeout=3)
            m = re.search(r"x:(\d+)\s+y:(\d+)", out.stdout or "")
            return (int(m.group(1)), int(m.group(2))) if m else None
        if plat == "macos":
            out = subprocess.run(
                ["osascript", "-e",
                 'tell application "System Events" to get position of mouse'],
                capture_output=True, text=True, timeout=3)
            nums = re.findall(r"-?\d+", out.stdout or "")
            return (int(nums[0]), int(nums[1])) if len(nums) >= 2 else None
    except Exception:
        return None
    return None


def _check_stop_takeover(baseline_cursor=None):
    if _state["stopped"]:
        raise MangoError("ASSIST_STOPPED",
                         "Assist da dung: " + _state["stop_reason"],
                         retryable=False)
    if _esc_pressed():
        _state["stopped"] = True
        _state["stop_reason"] = "user pressed Esc"
        raise MangoError("ASSIST_STOPPED", "Nguoi dung bam Esc — dung.",
                         retryable=False)
    if baseline_cursor and _state["mode"] in ("background", "guide",
                                              "dry_run"):
        cur = _cursor_pos()
        if cur and (abs(cur[0] - baseline_cursor[0]) > 24 or
                    abs(cur[1] - baseline_cursor[1]) > 24):
            _state["stopped"] = True
            _state["stop_reason"] = "user takeover (pointer moved)"
            raise MangoError(
                "USER_TAKEOVER",
                "Con tro bi nguoi dung di chuyen trong luc assist chay "
                "nen (background/guide) — dung de nhuong may.",
                retryable=False)


# ---------------- latency ----------------

def record_latency(tool, stages, ok=True):
    """Ghi 1 ban ghi latency. stages: dict observation/transport/
    inference/dispatch/app/feedback (ms, co the thieu)."""
    rec = {"ts": _now_ms(), "tool": tool, "ok": bool(ok)}
    for key in ("observation", "transport", "inference", "dispatch",
                "app", "feedback"):
        val = (stages or {}).get(key + "_ms", (stages or {}).get(key))
        if isinstance(val, (int, float)) and val >= 0:
            rec[key + "_ms"] = round(float(val), 2)
    if len(rec) > 3:
        rec["total_ms"] = round(sum(
            v for k, v in rec.items() if k.endswith("_ms")), 2)
    with _lock:
        _state["latency"].append(rec)
        del _state["latency"][:-200]
    return rec


def _agg(values):
    if not values:
        return None
    vals = sorted(values)

    def pct(p):
        idx = min(len(vals) - 1, int(round(p / 100.0 * (len(vals) - 1))))
        return vals[idx]
    return {"count": len(vals), "avg_ms": round(sum(vals) / len(vals), 2),
            "p50_ms": pct(50), "p95_ms": pct(95), "max_ms": vals[-1]}


def latency_metrics(config=None, reset=False, limit=50):
    with _lock:
        rows = list(_state["latency"])
        if reset:
            _state["latency"] = []
    stages = {}
    for key in ("observation", "transport", "inference", "dispatch",
                "app", "feedback", "total"):
        stages[key] = _agg([r[key + "_ms"] for r in rows
                            if key + "_ms" in r])
    by_tool = {}
    for r in rows:
        by_tool.setdefault(r["tool"], []).append(r.get("total_ms"))
    return {
        "ok": True, "version": ASSIST_VERSION, "platform": _platform(),
        "count": len(rows), "stages": stages,
        "by_tool_total": {t: _agg([v for v in vals if v is not None])
                          for t, vals in sorted(by_tool.items())},
        "recent": rows[-max(1, min(int(limit or 50), 200)):],
        "note": "observation/inference do agent goi cung cap qua "
                "_latency; transport do Server do; dispatch/app/feedback "
                "do client do.",
    }


# ---------------- element resolution (adapter) ----------------

def _norm_element(el):
    rect = el.get("rect") or [el.get("x", 0), el.get("y", 0),
                              el.get("width", 0), el.get("height", 0)]
    rect = [int(v or 0) for v in rect[:4]]
    center = el.get("center") or [rect[0] + rect[2] // 2,
                                  rect[1] + rect[3] // 2]
    name = el.get("name") or el.get("title") or ""
    role = el.get("control_type") or el.get("role") or ""
    is_pw = bool(el.get("is_password")) or "password" in str(role).lower() \
        or "secure" in str(role).lower()
    out = {"name": name, "role": role, "rect": rect,
           "center": [int(center[0]), int(center[1])],
           "enabled": el.get("enabled", True),
           "is_password": is_pw,
           "automation_id": el.get("automation_id", "")}
    # Khong bao gio tra gia tri o mat khau.
    if not is_pw and el.get("value") not in (None, ""):
        out["value"] = str(el["value"])[:200]
    return out


def resolve_element(config, name=None, control_type=None,
                    window_title=None, app=None, ref=None):
    """Tim phan tu theo ten/ref. Tra dict chuan hoa hoac nem loi."""
    if ref and isinstance(ref, dict) and ref.get("name"):
        name = name or ref["name"]
        window_title = window_title or ref.get("window_title")
        control_type = control_type or ref.get("role")
    if not (name or "").strip():
        raise invalid_args("Can name (ten phan tu) hoac ref co name.")
    plat = _platform()
    if plat == "windows":
        from . import uia
        found = uia.find(name, control_type=control_type,
                         window_title=window_title or app, max_results=5)
        if not found:
            raise MangoError("ELEMENT_NOT_FOUND",
                             f"Khong thay phan tu '{name}' qua UIA.",
                             retryable=True)
        el = _norm_element(found[0])
        el["window_title"] = window_title or app or ""
        el["matches"] = len(found)
        return el
    if plat == "macos":
        core = _core()
        items = core._ui_elements(window_title or app)
        needle = name.strip().lower()
        hits = [i for i in items
                if needle in ((i.get("title", "") + " " +
                               ("" if "secure" in str(i.get("role", "")).lower()
                                else i.get("value", ""))).lower())
                and (not control_type or control_type.lower()
                     in str(i.get("role", "")).lower())]
        if not hits:
            raise MangoError("ELEMENT_NOT_FOUND",
                             f"Khong thay phan tu '{name}' qua Accessibility.",
                             retryable=True)
        el = _norm_element(hits[0])
        el["window_title"] = window_title or app or ""
        el["matches"] = len(hits)
        return el
    # Linux: AT-SPI neu co, khong thi chi cua so X11.
    hits = _atspi_find(name, control_type, window_title or app)
    if hits:
        el = _norm_element(hits[0])
        el["window_title"] = window_title or app or ""
        el["matches"] = len(hits)
        return el
    raise MangoError(
        "ELEMENT_NOT_FOUND",
        f"Khong thay phan tu '{name}' tren Linux (AT-SPI khong co/khong "
        "thay; xwininfo chi liet ke cua so).",
        detail="Can python3-gi + at-spi2 va app bat accessibility; "
               "Wayland gioi han hon X11.",
        retryable=True)


def _atspi():
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
        return Atspi
    except Exception:
        return None


def _atspi_walk(node, depth=0, budget=None):
    if budget is None:
        budget = [3000]
    if depth > 12 or budget[0] <= 0:
        return
    budget[0] -= 1
    yield node
    try:
        count = node.get_child_count()
    except Exception:
        return
    for i in range(min(count, 200)):
        try:
            child = node.get_child_at_index(i)
        except Exception:
            continue
        if child is not None:
            yield from _atspi_walk(child, depth + 1, budget)


def _atspi_info(node):
    try:
        comp = node.get_component_iface()
        ext = comp.get_extents(0) if comp else None  # DESKTOP_COORDS=0
        rect = [ext.x, ext.y, ext.width, ext.height] if ext else [0, 0, 0, 0]
    except Exception:
        rect = [0, 0, 0, 0]
    try:
        role = node.get_role_name()
    except Exception:
        role = ""
    return {"name": node.get_name() or "", "role": role, "rect": rect,
            "is_password": "password" in str(role).lower()}


def _atspi_find(name, control_type=None, app=None):
    Atspi = _atspi()
    if Atspi is None:
        return []
    needle = name.strip().lower()
    hits = []
    try:
        desktop = Atspi.get_desktop(0)
        for node in _atspi_walk(desktop):
            try:
                nm = (node.get_name() or "")
            except Exception:
                continue
            if needle not in nm.lower():
                continue
            info = _atspi_info(node)
            if control_type and control_type.lower() not in info["role"].lower():
                continue
            if app:
                # Kiem tra app chu qua ancestor gan nhat co role application
                pass
            hits.append(info)
            if len(hits) >= 5:
                break
    except Exception:
        return []
    return hits


def _atspi_act(action, name, text=None, direction="down", amount=3):
    Atspi = _atspi()
    if Atspi is None:
        raise MangoError("BACKGROUND_UNSUPPORTED",
                         "Linux chua co AT-SPI (python3-gi/at-spi2).",
                         retryable=False)
    needle = name.strip().lower()
    desktop = Atspi.get_desktop(0)
    for node in _atspi_walk(desktop):
        if needle not in (node.get_name() or "").lower():
            continue
        info = _norm_element(_atspi_info(node))
        if action in ("click", "toggle", "select"):
            iface = node.get_action_iface()
            if iface and iface.get_n_actions() > 0:
                iface.do_action(0)
                return {**info, "method": "atspi_action"}
            raise MangoError("BACKGROUND_UNSUPPORTED",
                             "Phan tu AT-SPI khong co action.",
                             retryable=False)
        if action in ("type", "set_value"):
            iface = node.get_editable_text_iface()
            if iface:
                if action == "set_value":
                    iface.set_text_contents(text or "")
                else:
                    iface.insert_text(-1, text or "", len(text or ""))
                return {**info, "method": "atspi_editable_text"}
            raise MangoError("BACKGROUND_UNSUPPORTED",
                             "Phan tu AT-SPI khong sua text duoc.",
                             retryable=False)
        if action == "scroll":
            iface = node.get_action_iface()
            if iface:
                for idx in range(iface.get_n_actions()):
                    nm = (iface.get_action_name(idx) or "").lower()
                    if direction in nm or "scroll" in nm:
                        for _ in range(max(1, int(amount))):
                            iface.do_action(idx)
                        return {**info, "method": "atspi_scroll"}
            raise MangoError("BACKGROUND_UNSUPPORTED",
                             "Phan tu AT-SPI khong co scroll action.",
                             retryable=False)
    raise MangoError("ELEMENT_NOT_FOUND",
                     f"Khong thay '{name}' qua AT-SPI.", retryable=True)


def _mac_ax_act(config, action, name, text=None, app=None,
                window_title=None, direction="down", amount=3):
    """AXPress/set value qua System Events, khong di con tro."""
    core = _core()
    q = core._applescript_quote
    proc = app or window_title
    if action in ("click", "toggle", "select"):
        script = f'''
tell application "System Events"
  set targetProc to first process whose frontmost is true
  {("set targetProc to first process whose name contains " + q(proc)) if proc else ""}
  set els to entire contents of targetProc
  repeat with el in els
    try
      if (name of el as text) contains {q(name)} then
        perform action "AXPress" of el
        return "ok:" & (role of el as text)
      end if
    end try
  end repeat
  return "notfound"
end tell'''
    elif action in ("type", "set_value"):
        script = f'''
tell application "System Events"
  set targetProc to first process whose frontmost is true
  {("set targetProc to first process whose name contains " + q(proc)) if proc else ""}
  set els to entire contents of targetProc
  repeat with el in els
    try
      if (name of el as text) contains {q(name)} then
        set value of el to {q(text or "")}
        return "ok:" & (role of el as text)
      end if
    end try
  end repeat
  return "notfound"
end tell'''
    elif action == "scroll":
        act = "AXScrollDownByPage" if direction == "down" else "AXScrollUpByPage"
        script = f'''
tell application "System Events"
  set targetProc to first process whose frontmost is true
  {("set targetProc to first process whose name contains " + q(proc)) if proc else ""}
  set els to entire contents of targetProc
  repeat with el in els
    try
      if (name of el as text) contains {q(name)} then
        repeat {max(1, int(amount))} times
          perform action "{act}" of el
        end repeat
        return "ok:" & (role of el as text)
      end if
    end try
  end repeat
  return "notfound"
end tell'''
    else:
        raise MangoError("BACKGROUND_UNSUPPORTED",
                         f"AX khong ho tro action {action} nen.",
                         retryable=False)
    out = core._osascript(script, timeout=30).strip()
    if not out.startswith("ok:"):
        raise MangoError("BACKGROUND_UNSUPPORTED",
                         f"AX khong thao tac duoc '{name}' (app co the "
                         "khong ho tro Accessibility/AXPress).",
                         detail=out[:200], retryable=True)
    return {"method": "ax_" + action, "role": out[3:]}


# ---------------- overlay / guide ----------------

def _show_marker(config, marker):
    """Hien marker. Windows: MangoOverlay qua overlay_state.json.
    Mac/Linux: tkinter companion neu co, khong thi notify + toa do."""
    plat = _platform()
    _state["marker"] = marker
    if plat == "windows":
        try:
            from . import overlay
            if not overlay.status().get("bound"):
                overlay.bind(config)
            # set_marker ensure_running on-demand + hen tu thoat sau grace.
            return overlay.set_marker(marker)
        except Exception as exc:
            return {"rendered": False, "reason": str(exc)[:200]}
    # Mac/Linux simple overlay bang tkinter (subprocess, tu tat).
    rendered = _tk_marker(marker)
    if rendered:
        return {"rendered": True, "method": "tkinter_overlay",
                "note": "Overlay don gian; click-through khong dam bao "
                        "tren moi compositor."}
    try:
        _core().notify_on_screen(
            config, marker.get("label") or "Mango guide",
            int(marker.get("duration_seconds", 5)))
    except Exception:
        pass
    return {"rendered": False, "method": "notify_only",
            "note": "Khong co overlay native/tkinter tren may nay; "
                    "tra toa do marker de agent/user tu dinh vi."}


def _tk_marker(marker):
    try:
        import tkinter  # noqa: F401
    except Exception:
        return False
    rect = marker.get("rect") or [marker.get("x", 0), marker.get("y", 0),
                                  60, 60]
    label = str(marker.get("label") or "")[:80]
    dur = int(marker.get("duration_seconds", 5) * 1000)
    code = (
        "import tkinter as tk,sys\n"
        "x,y,w,h,label,dur=int(sys.argv[1]),int(sys.argv[2]),int(sys.argv[3]),int(sys.argv[4]),sys.argv[5],int(sys.argv[6])\n"
        "r=tk.Tk();r.overrideredirect(True);r.attributes('-topmost',True)\n"
        "try:r.attributes('-alpha',0.85)\n"
        "except Exception:pass\n"
        "r.geometry(f'{max(w,80)}x{max(h,40)}+{x}+{y}')\n"
        "c=tk.Canvas(r,highlightthickness=3,highlightbackground='#22c55e',bg='white')\n"
        "c.pack(fill='both',expand=True)\n"
        "c.create_oval(4,4,max(w,80)-4,max(h,40)-4,outline='#22c55e',width=3)\n"
        "c.create_text(max(w,80)//2,max(h,40)//2,text=label,fill='#14532d')\n"
        "r.after(dur,r.destroy);r.mainloop()\n")
    try:
        subprocess.Popen(
            [sys.executable, "-c", code, str(rect[0]), str(rect[1]),
             str(rect[2]), str(rect[3]), label, str(dur)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False


def _clear_marker(config):
    _state["marker"] = None
    if _platform() == "windows":
        try:
            from . import overlay
            if not overlay.status().get("bound"):
                overlay.bind(config)
            return overlay.set_marker(None)
        except Exception:
            pass
    return {"rendered": False, "cleared": True}


# ---------------- safety gate ----------------

def _gate(action, continuation=None):
    """Tra None neu duoc chay, hoac dict confirmation_required."""
    risks = risk_of(action)
    if not risks:
        return None
    token = secrets.token_urlsafe(18)
    with _lock:
        _state["pending"][token] = {
            "action": dict(action), "risks": risks,
            "expires": time.time() + 120,
            "continuation": continuation}
    return {"ok": False, "confirmation_required": True,
            "confirmation_token": token, "risks": risks,
            "expires_in_seconds": 120,
            "action": _redact(action),
            "message": "Hanh dong nhay cam (" + ",".join(risks) +
                       ") — chua lam gi. Goi assist_confirm voi token "
                       "de xac nhan chay dung hanh dong nay."}


def assist_confirm(config, confirmation_token=None, token=None):
    tok = confirmation_token or token or ""
    with _lock:
        pend = _state["pending"].pop(tok, None)
    if not pend:
        raise MangoError("CONFIRMATION_INVALID",
                         "Token xac nhan khong hop le/da dung.",
                         retryable=False)
    if time.time() > pend["expires"]:
        raise MangoError("CONFIRMATION_EXPIRED",
                         "Token xac nhan da het han (120s).",
                         retryable=True)
    _check_stop_takeover()
    result = _execute_action(config, pend["action"], confirmed=True)
    out = {"ok": True, "confirmed": True, "risks": pend["risks"],
           "result": result}
    cont = pend.get("continuation")
    if cont:
        out["continuation"] = command_batch(config, **cont)
    return out


# ---------------- core action execution ----------------

def _execute_action(config, action, confirmed=False):
    """Chay 1 hanh dong chuan hoa theo mode hien tai (da qua gate)."""
    act = str(action.get("action", "")).lower()
    if act not in ACTIONS:
        raise invalid_args(f"action khong hop le: {act!r}, hop le {ACTIONS}")
    mode = _state["mode"]
    name = action.get("name")
    window_title = action.get("window_title")
    app = action.get("app")
    text = action.get("text", action.get("value", ""))
    allow_fallback = bool(action.get("allow_fallback"))
    _check_stop_takeover(action.get("_baseline_cursor"))
    if mode == "guide":
        return guide_marker(config, name=name, window_title=window_title,
                            app=app, label=action.get("label") or name,
                            x=action.get("x"), y=action.get("y"),
                            rect=action.get("rect"))
    if mode == "dry_run":
        return dry_run_action(config, **{k: v for k, v in action.items()
                                         if not k.startswith("_")})
    if act == "wait":
        ms = int(action.get("ms", action.get("amount", 500)))
        time.sleep(min(max(ms, 0), 10000) / 1000.0)
        return {"ok": True, "waited_ms": ms, "method": "wait"}
    if act == "open":
        return _open_background(config, app or name or text,
                                allow_fallback=allow_fallback)
    if act == "focus":
        if mode == "background" and not allow_fallback:
            raise MangoError("BACKGROUND_UNSUPPORTED",
                             "Focus cua so la thao tac Drive (cuop focus); "
                             "mode background khong lam. Dat "
                             "allow_fallback=true neu chap nhan Drive.",
                             retryable=False)
        return _core().focus_window(config, window_title or app or name)
    if act == "press":
        key = str(action.get("key") or name or "").strip()
        if mode == "background" and not allow_fallback:
            raise MangoError("BACKGROUND_UNSUPPORTED",
                             "Press phim vat ly khong phai background; "
                             "dung click/type tren phan tu, hoac "
                             "allow_fallback=true de Drive.",
                             retryable=False)
        return _press_key(config, key)
    if act == "scroll" and not name:
        if mode == "background" and not allow_fallback:
            raise MangoError("BACKGROUND_UNSUPPORTED",
                             "Scroll nen can ten phan tu cuon (scroll "
                             "pattern/AX/AT-SPI); scroll khong muc tieu "
                             "la Drive.", retryable=False)
        clicks = int(action.get("amount", 3))
        if str(action.get("direction", "down")).lower() == "up":
            clicks = -abs(clicks)
        return _core().mouse_scroll(config, clicks)
    # Cac action tren phan tu: recheck ref truoc khi lam.
    el = None
    if name or action.get("ref"):
        el = resolve_element(config, name=name,
                             control_type=action.get("control_type"),
                             window_title=window_title, app=app,
                             ref=action.get("ref"))
        _recheck_ref(action.get("ref"), el)
        action = {**action, "is_password": el["is_password"]}
        if not confirmed:
            gated = _gate(action)
            if gated:
                return gated
    if mode == "background":
        return _background_act(config, act, action, el)
    # Drive: uu tien background pattern neu duoc, khong thi chuot/phim.
    try:
        return _background_act(config, act, action, el)
    except MangoError as exc:
        if exc.code not in ("BACKGROUND_UNSUPPORTED", "UIA_UNAVAILABLE"):
            raise
    return _drive_act(config, act, action, el)


def _recheck_ref(ref, el):
    if not isinstance(ref, dict) or not ref.get("rect"):
        return
    old = ref["rect"]
    oc = [old[0] + old[2] // 2, old[1] + old[3] // 2]
    nc = el["center"]
    if abs(oc[0] - nc[0]) > 40 or abs(oc[1] - nc[1]) > 40:
        raise MangoError(
            "ELEMENT_MOVED",
            f"Phan tu '{el['name']}' da doi vi tri ({oc} -> {nc}) so voi "
            "ref cu — dung de tranh thao tac nham, hay quan sat lai.",
            retryable=True)


def _background_act(config, act, action, el):
    plat = _platform()
    name = action.get("name") or (el or {}).get("name")
    text = action.get("text", action.get("value", ""))
    direction = str(action.get("direction", "down")).lower()
    amount = int(action.get("amount", 3))
    if plat == "windows":
        from . import uia
        out = uia.background_act(
            act, name, text=text,
            control_type=action.get("control_type"),
            window_title=action.get("window_title") or action.get("app"),
            direction=direction, amount=amount)
        return {"ok": True, "mode": _state["mode"], "pointer_moved": False,
                **out}
    if plat == "macos":
        out = _mac_ax_act(config, act, name, text=text,
                          app=action.get("app"),
                          window_title=action.get("window_title"),
                          direction=direction, amount=amount)
        return {"ok": True, "mode": _state["mode"], "pointer_moved": False,
                "element": el, **out}
    out = _atspi_act(act, name, text=text, direction=direction,
                     amount=amount)
    return {"ok": True, "mode": _state["mode"], "pointer_moved": False,
            **out}


def _drive_act(config, act, action, el):
    core = _core()
    name = action.get("name")
    text = action.get("text", action.get("value", ""))
    if act in ("click", "toggle", "select"):
        if el and el["rect"][2] > 0:
            core.mouse_click(config, el["center"][0], el["center"][1])
            return {"ok": True, "method": "drive_mouse_click",
                    "pointer_moved": True, "element": el}
        raise MangoError("ELEMENT_NO_POSITION",
                         "Phan tu khong co toa do de Drive click.",
                         retryable=False)
    if act in ("type", "set_value"):
        if el and el["rect"][2] > 0:
            core.mouse_click(config, el["center"][0], el["center"][1])
            if act == "set_value":
                core.keyboard_hotkey(config, ["ctrl", "a"]
                                     if _platform() != "macos"
                                     else ["command", "a"])
            core.keyboard_type(config, text or "")
            return {"ok": True, "method": "drive_type",
                    "pointer_moved": True, "element": el}
        core.keyboard_type(config, text or "")
        return {"ok": True, "method": "drive_type_focused",
                "pointer_moved": False}
    if act == "scroll":
        clicks = int(action.get("amount", 3))
        if str(action.get("direction", "down")).lower() == "up":
            clicks = -abs(clicks)
        if el and el["rect"][2] > 0:
            core.scroll_at(config, el["center"][0], el["center"][1], clicks)
        else:
            core.mouse_scroll(config, clicks)
        return {"ok": True, "method": "drive_scroll",
                "pointer_moved": True, "element": el}
    raise MangoError("BACKGROUND_UNSUPPORTED",
                     f"Khong Drive duoc action {act}.", retryable=False)


def _press_key(config, key):
    core = _core()
    k = key.strip().lower()
    aliases = {"enter": "enter", "return": "enter", "esc": "esc",
               "escape": "esc", "tab": "tab", "space": "space",
               "backspace": "backspace", "delete": "delete",
               "up": "up", "down": "down", "left": "left",
               "right": "right", "home": "home", "end": "end",
               "pageup": "pageup", "pagedown": "pagedown"}
    if "+" in k:
        return core.keyboard_hotkey(config, [p.strip() for p in k.split("+")])
    if k in ("shift+tab", "shift tab"):
        return core.keyboard_hotkey(config, ["shift", "tab"])
    return core.keyboard_hotkey(config, [aliases.get(k, k)])


def _open_background(config, target, allow_fallback=False):
    if not target:
        raise invalid_args("open can app/path.")
    plat = _platform()
    try:
        if plat == "macos":
            subprocess.Popen(["open", "-g", "-a", str(target)],
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            method = "open_-g_background"
        elif plat == "linux":
            subprocess.Popen(["gtk-launch", str(target)],
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            method = "gtk-launch_background"
        else:
            subprocess.Popen([str(target)], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL,
                             creationflags=getattr(subprocess,
                                                   "CREATE_NO_WINDOW", 0))
            method = "popen_background"
        return {"ok": True, "method": method, "pointer_moved": False,
                "target": str(target)}
    except Exception as exc:
        if not allow_fallback:
            raise MangoError("BACKGROUND_UNSUPPORTED",
                             f"Khong mo nen duoc '{target}': {exc}",
                             retryable=True)
        return _core().open_path(config, str(target))


# ---------------- public tools ----------------

def assist_status(config=None):
    plat = _platform()
    caps = {
        "windows": {"background": "UIA patterns (Invoke/Toggle/Value/"
                                  "Selection/Scroll)",
                    "overlay": "MangoOverlay.exe marker (on-demand, "
                               "khong thuong tru khi idle)",
                    "esc_stop": True, "takeover": "pointer-move"},
        "macos": {"background": "Accessibility AXPress/set-value qua "
                                "System Events (can quyen Accessibility)",
                  "overlay": "tkinter companion neu co, khong thi "
                             "notify + toa do",
                  "esc_stop": "assist_stop tool (khong bat Esc toan cuc)",
                  "takeover": "pointer-move (osascript)"},
        "linux": {"background": "AT-SPI neu co python3-gi/at-spi2; "
                                "khong co thi bao unsupported, fallback "
                                "xdotool chi khi allow_fallback",
                  "overlay": "tkinter companion neu co, khong thi "
                             "notify-send + toa do; Wayland gioi han",
                  "esc_stop": "assist_stop tool",
                  "takeover": "pointer-move (xdotool, X11)"},
    }[plat]
    _marker = _state.get("marker")
    if isinstance(_marker, dict) and float(_marker.get("until") or 0) <= time.time():
        _state["marker"] = None
    overlay_status = None
    if plat == "windows":
        try:
            from . import overlay as _ov
            if config is not None and not _ov.status().get("bound"):
                _ov.bind(config)
            overlay_status = _ov.status()
        except Exception as exc:
            overlay_status = {"enabled": True, "bound": False,
                              "running": False, "error": str(exc)[:200]}
    return {"ok": True, "version": ASSIST_VERSION, "platform": plat,
            "overlay": overlay_status,
            "mode": _state["mode"], "stopped": _state["stopped"],
            "stop_reason": _state["stop_reason"],
            "marker": _state["marker"],
            "streams": sorted(_state["streams"].keys()),
            "pending_confirmations": len(_state["pending"]),
            "capabilities": caps, "voice": False}


def assist_mode_set(config=None, mode=None):
    if mode not in MODES:
        raise invalid_args(f"mode phai la mot trong {MODES}")
    _state["mode"] = mode
    _state["stopped"] = False
    _state["stop_reason"] = ""
    return {"ok": True, "mode": mode,
            "note": {"drive": "Dieu khien nhu cu (chuot/phim duoc phep).",
                     "background": "Chi UIA/AX/AT-SPI, khong di con tro; "
                                   "tool con tro cu bi chan.",
                     "guide": "Chi chi marker, khong bao gio thao tac.",
                     "dry_run": "Chi xem truoc + marker, khong thao tac."}[mode]}


def assist_stop(config=None, clear=False, reason=""):
    if clear:
        _state["stopped"] = False
        _state["stop_reason"] = ""
        return {"ok": True, "stopped": False}
    _state["stopped"] = True
    _state["stop_reason"] = reason or "assist_stop called"
    for sid in list(_state["streams"]):
        _state["streams"][sid]["active"] = False
    if config is not None:
        _clear_marker(config)
    return {"ok": True, "stopped": True, "reason": _state["stop_reason"],
            "note": "Bat lai bang assist_mode_set hoac assist_stop(clear=true)."}


def background_action(config, action="click", name=None, text=None,
                      value=None, window_title=None, app=None,
                      control_type=None, direction="down", amount=3,
                      key=None, ref=None, allow_fallback=False,
                      label=None, _latency=None):
    """Thao tac nen tren app dich, khong di con tro (UIA/AX/AT-SPI).
    Chi fallback Drive khi allow_fallback=true (va se bao ro)."""
    _require_input(config)
    if _state["mode"] in ("guide", "dry_run"):
        raise MangoError("MODE_ENFORCED",
                         f"Mode {_state['mode']} khong cho background_action "
                         "chay that; dung guide_marker/dry_run_action.",
                         retryable=False)
    act = {"action": action, "name": name, "text": text, "value": value,
           "window_title": window_title, "app": app,
           "control_type": control_type, "direction": direction,
           "amount": amount, "key": key, "ref": ref,
           "allow_fallback": allow_fallback, "label": label,
           "_baseline_cursor": _cursor_pos()}
    t0 = time.time()
    gated = _gate(act)
    if gated:
        return gated
    try:
        out = _execute_action(config, act)
    except MangoError as exc:
        if exc.code == "BACKGROUND_UNSUPPORTED" and allow_fallback \
                and _state["mode"] == "background":
            el = None
            if name:
                try:
                    el = resolve_element(config, name=name,
                                         control_type=control_type,
                                         window_title=window_title, app=app)
                except MangoError:
                    el = None
            out = _drive_act(config, str(action).lower(), act, el)
            out["fallback"] = "drive"
            out["fallback_reason"] = exc.message
        else:
            raise
    record_latency("background_action",
                   {**(_latency or {}),
                    "app_ms": (time.time() - t0) * 1000})
    return out


def guide_marker(config, name=None, window_title=None, app=None,
                 label=None, x=None, y=None, rect=None,
                 shape="circle", duration_seconds=6, control_type=None,
                 clear=False):
    """Chi marker/label/vong/ mui ten — KHONG BAO GIO thao tac."""
    if clear:
        return {"ok": True, "acted": False, **_clear_marker(config)}
    el = None
    if name:
        el = resolve_element(config, name=name, control_type=control_type,
                             window_title=window_title, app=app)
        rect = rect or el["rect"]
        x = el["center"][0] if x is None else x
        y = el["center"][1] if y is None else y
    if x is None or y is None:
        raise invalid_args("guide_marker can name hoac x/y.")
    marker = {"x": int(x), "y": int(y),
              "rect": [int(v) for v in (rect or [x - 30, y - 30, 60, 60])],
              "label": label or name or "Mango guide",
              "shape": shape if shape in ("circle", "arrow", "box")
              else "circle",
              "duration_seconds": max(1, min(int(duration_seconds), 60)),
              "until": int(time.time()) + max(1, min(int(duration_seconds), 60)),
              "style": "guide"}
    shown = _show_marker(config, marker)
    return {"ok": True, "acted": False, "marker": marker,
            "element": el, "overlay": shown}


def dry_run_action(config, action="click", name=None, text=None,
                   value=None, window_title=None, app=None,
                   control_type=None, direction="down", amount=3,
                   key=None, ref=None, label=None, **_kw):
    """Xem truoc hanh dong tren muc tieu + marker; khong lam that."""
    act = {"action": action, "name": name, "text": text, "value": value,
           "window_title": window_title, "app": app,
           "control_type": control_type, "direction": direction,
           "amount": amount, "key": key, "ref": ref, "label": label}
    el = None
    if name or ref:
        el = resolve_element(config, name=name, control_type=control_type,
                             window_title=window_title, app=app, ref=ref)
        _recheck_ref(ref, el)
        act["is_password"] = el["is_password"]
    marker = None
    if el:
        marker = {"x": el["center"][0], "y": el["center"][1],
                  "rect": el["rect"],
                  "label": "Dry-run: " + (label or name or action),
                  "shape": "box", "duration_seconds": 6,
                  "until": int(time.time()) + 6, "style": "dry_run"}
        shown = _show_marker(config, marker)
    else:
        shown = {"rendered": False}
    return {"ok": True, "acted": False, "dry_run": True,
            "planned_action": _redact(act), "element": el,
            "risks": risk_of(act), "marker": marker, "overlay": shown,
            "would_require_confirmation": bool(risk_of(act))}


# ---------------- instant command parser ----------------

def parse_instant(command):
    """Parser lenh text tuc thi (EN/VI, khong voice). Tra action dict."""
    raw = str(command or "").strip()
    if not raw:
        raise invalid_args("command rong.")
    low = _strip_accents(raw).lower()
    m = re.match(r"^(scroll|cuon)\s+(down|xuong|up|len)(?:\s+(\d+))?$", low)
    if m:
        return {"action": "scroll",
                "direction": "down" if m.group(2) in ("down", "xuong") else "up",
                "amount": int(m.group(3) or 3)}
    if low in ("tab",):
        return {"action": "press", "key": "tab"}
    if low in ("shift tab", "shift+tab"):
        return {"action": "press", "key": "shift+tab"}
    m = re.match(r"^(press|nhan phim|bam phim)\s+(.+)$", low)
    if m:
        return {"action": "press", "key": m.group(2).strip()}
    if low in ("enter", "esc", "escape"):
        return {"action": "press", "key": low}
    words = raw.split(None, 1)
    verb = _strip_accents(words[0]).lower() if words else ""
    rest = words[1].strip() if len(words) > 1 else ""
    if verb in ("type", "go", "nhap") and rest:
        m = re.match(r"^(.+?)\s+(?:into|vao|vào)\s+(.+)$", rest,
                     re.IGNORECASE)
        if m:
            return {"action": "type", "text": m.group(1),
                    "name": m.group(2).strip()}
        return {"action": "type", "text": rest, "name": None}
    if verb in ("open", "mo") and rest:
        return {"action": "open", "app": rest}
    if verb in ("focus",) and rest:
        return {"action": "focus", "window_title": rest}
    if low.startswith(("chuyen toi ", "chuyen sang ")):
        return {"action": "focus",
                "window_title": raw.split(None, 2)[2].strip()}
    if verb in ("guide", "chi") and rest:
        return {"action": "guide", "name": rest}
    m = re.match(r"^(?:wait|cho)\s+(\d+)\s*(ms|s|giay)?$", low)
    if m:
        ms = int(m.group(1)) * (1000 if m.group(2) in ("s", "giay") else 1)
        return {"action": "wait", "ms": ms}
    if verb in ("click", "bam", "nhan", "chon") and rest:
        return {"action": "click", "name": rest}
    raise MangoError(
        "INSTANT_PARSE_FAILED",
        f"Khong hieu lenh tuc thi: {raw!r}. Vi du: 'scroll down 3', "
        "'tab', 'press enter', 'click Save', 'type hello into Name', "
        "'open Notepad', 'cuon xuong', 'bam Luu'.",
        retryable=False)


def instant_command(config, command=None, text=None, window_title=None,
                    app=None, allow_fallback=False, _latency=None):
    command = command or text
    _require_input(config)
    t0 = time.time()
    act = parse_instant(command)
    act.update({"window_title": window_title, "app": app,
                "allow_fallback": allow_fallback,
                "_baseline_cursor": _cursor_pos()})
    if act["action"] == "guide":
        out = guide_marker(config, name=act["name"],
                           window_title=window_title, app=app)
        return {"ok": True, "parsed": act, "result": out}
    gated = _gate(act)
    if gated:
        return {"parsed": {k: v for k, v in act.items()
                           if not k.startswith("_")}, **gated}
    out = _execute_action(config, act)
    record_latency("instant_command",
                   {**(_latency or {}), "app_ms": (time.time() - t0) * 1000})
    return {"ok": True, "parsed": {k: v for k, v in act.items()
                                   if not k.startswith("_")},
            "result": out}


def command_batch(config, lines=None, steps=None, stop_on_error=True,
                  delay_ms=0, window_title=None, app=None,
                  allow_fallback=False, _latency=None):
    """Chay tuan tu tung dong/buoc; dung khi loi/xac nhan/Esc/takeover.
    Ref phan tu duoc kiem tra lai truoc moi buoc (ELEMENT_MOVED)."""
    _require_input(config)
    items = []
    if lines:
        if isinstance(lines, str):
            lines = [l for l in lines.splitlines() if l.strip()]
        items = [{"command": l} for l in lines]
    if steps:
        items += list(steps)
    if not items:
        raise invalid_args("command_batch can lines hoac steps.")
    if len(items) > 100:
        raise invalid_args("command_batch toi da 100 buoc.")
    baseline = _cursor_pos()
    results = []
    t_start = time.time()
    for idx, item in enumerate(items):
        step_t0 = time.time()
        try:
            _check_stop_takeover(baseline)
            if isinstance(item, str):
                item = {"command": item}
            if item.get("command"):
                act = parse_instant(item["command"])
            elif item.get("tool"):
                act = None
                out = _run_tool_step(config, item)
            else:
                act = dict(item)
            if act is not None:
                act.setdefault("window_title", window_title)
                act.setdefault("app", app)
                act.setdefault("allow_fallback", allow_fallback)
                act["_baseline_cursor"] = baseline
                if act.get("action") == "guide":
                    out = guide_marker(config, name=act.get("name"),
                                       window_title=window_title, app=app)
                else:
                    gated = _gate(act, continuation={
                        "steps": items[idx + 1:],
                        "stop_on_error": stop_on_error,
                        "delay_ms": delay_ms,
                        "window_title": window_title, "app": app,
                        "allow_fallback": allow_fallback}
                        if idx + 1 < len(items) else None)
                    if gated:
                        results.append({"step": idx + 1, "ok": False,
                                        **gated})
                        return {"ok": False, "stopped_at": idx + 1,
                                "reason": "confirmation_required",
                                "remaining": len(items) - idx - 1,
                                "results": results}
                    out = _execute_action(config, act)
            results.append({"step": idx + 1, "ok": True,
                            "ts": _now_ms(),
                            "latency_ms": round((time.time() - step_t0) * 1000, 2),
                            "result": out})
            if isinstance(out, dict) and out.get("confirmation_required"):
                return {"ok": False, "stopped_at": idx + 1,
                        "reason": "confirmation_required",
                        "remaining": len(items) - idx - 1,
                        "results": results}
        except MangoError as exc:
            results.append({"step": idx + 1, "ok": False, "ts": _now_ms(),
                            "error": exc.to_dict()})
            if stop_on_error or exc.code in ("ASSIST_STOPPED",
                                             "USER_TAKEOVER"):
                return {"ok": False, "stopped_at": idx + 1,
                        "reason": exc.code, "results": results}
        if delay_ms:
            time.sleep(min(int(delay_ms), 5000) / 1000.0)
    record_latency("command_batch",
                   {**(_latency or {}),
                    "app_ms": (time.time() - t_start) * 1000})
    return {"ok": all(r["ok"] for r in results), "steps": len(items),
            "results": results}


def _run_tool_step(config, item):
    """Buoc dang {tool, args}: chi cho tool assist/an toan, qua mode gate."""
    tool = str(item.get("tool", ""))
    allowed = {"background_action", "guide_marker", "dry_run_action",
               "instant_command", "assist_status", "latency_metrics",
               "screen_stream_poll"}
    if tool not in allowed:
        raise MangoError("BATCH_TOOL_DENIED",
                         f"Batch chi cho tool {sorted(allowed)}, "
                         f"khong cho {tool} (tranh vuot safety gate).",
                         retryable=False)
    fn = globals()[tool]
    return fn(config, **(item.get("args") or {}))


# ---------------- frame-diff stream ----------------

def _capture_rgba(config, window_title=None, app=None):
    """Chup man hinh -> (w,h,rgba bytes, crop_rect). Per-app: cat theo
    cua so dich neu tim thay."""
    plat = _platform()
    core = _core()
    if plat == "windows":
        from . import backend
        img = backend.screenshot_image().convert("RGBA")
        w, h = img.size
        rgba = img.tobytes()
    else:
        if plat == "macos":
            path = core._screencapture_png()
        else:
            path = core._screenshot_png()
        try:
            w, h, rgba = core._decode_png(path)
        finally:
            try:
                os.unlink(path)
            except Exception:
                pass
    crop = None
    target = window_title or app
    if target:
        try:
            wins = core.list_windows(config).get("windows", [])
        except Exception:
            wins = []
        needle = str(target).lower()
        for win in wins:
            title = str(win.get("title", ""))
            if needle in title.lower():
                x = max(0, int(win.get("left", win.get("x", 0)) or 0))
                y = max(0, int(win.get("top", win.get("y", 0)) or 0))
                ww = int(win.get("width", 0) or 0)
                hh = int(win.get("height", 0) or 0)
                if ww > 0 and hh > 0:
                    ww = min(ww, w - x)
                    hh = min(hh, h - y)
                    rows = []
                    for row in range(y, y + hh):
                        s = (row * w + x) * 4
                        rows.append(rgba[s:s + ww * 4])
                    return ww, hh, b"".join(rows), [x, y, ww, hh]
    return w, h, rgba, crop


def _password_rects(config, window_title=None, app=None):
    """Rect cac o mat khau de che (khong doc gia tri)."""
    plat = _platform()
    rects = []
    try:
        if plat == "windows":
            from . import uia
            root = uia._root(window_title or app)
            for node, _d in uia._walk(root, max_depth=10, max_nodes=3000):
                try:
                    if getattr(node, "IsPassword", False):
                        rects.append(uia._info(node)["rect"])
                except Exception:
                    continue
        elif plat == "macos":
            for el in _core()._ui_elements(window_title or app):
                if "secure" in str(el.get("role", "")).lower():
                    rects.append([el.get("x", 0), el.get("y", 0),
                                  el.get("width", 0), el.get("height", 0)])
        else:
            Atspi = _atspi()
            if Atspi is not None:
                for node in _atspi_walk(Atspi.get_desktop(0)):
                    info = _atspi_info(node)
                    if info["is_password"]:
                        rects.append(info["rect"])
    except Exception:
        pass
    return rects


def _mask_rects(w, h, rgba, rects, crop):
    if not rects:
        return rgba, 0
    buf = bytearray(rgba)
    ox, oy = (crop[0], crop[1]) if crop else (0, 0)
    masked = 0
    for rect in rects:
        x, y, rw, rh = [int(v or 0) for v in rect[:4]]
        x -= ox
        y -= oy
        for row in range(max(0, y), min(h, y + rh)):
            for col in range(max(0, x), min(w, x + rw)):
                s = (row * w + col) * 4
                buf[s:s + 4] = b"\x00\x00\x00\xff"
        masked += 1
    return bytes(buf), masked


def _downscale(w, h, rgba, max_width):
    if not max_width or w <= max_width:
        return w, h, rgba, 1.0
    scale = max_width / float(w)
    nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
    out = bytearray(nw * nh * 4)
    for dy in range(nh):
        sy = min(h - 1, int(dy / scale))
        for dx in range(nw):
            sx = min(w - 1, int(dx / scale))
            s = (sy * w + sx) * 4
            d = (dy * nw + dx) * 4
            out[d:d + 4] = rgba[s:s + 4]
    return nw, nh, bytes(out), scale


def _encode_frame(w, h, rgba, jpeg_quality=58):
    """Windows dung JPEG (PIL); Mac/Linux PNG (khong PIL chuan)."""
    if _platform() == "windows":
        try:
            from PIL import Image
            img = Image.frombytes("RGBA", (w, h), rgba).convert("RGB")
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=int(jpeg_quality))
            return "image/jpeg", buf.getvalue()
        except Exception:
            pass
    core = _core()
    if hasattr(core, "_encode_png_rgba"):
        return "image/png", core._encode_png_rgba(w, h, rgba)
    try:
        from PIL import Image
        buf = io.BytesIO()
        Image.frombytes("RGBA", (w, h), rgba).save(buf, format="PNG")
        return "image/png", buf.getvalue()
    except Exception:
        return "image/png", _encode_png_pure(w, h, rgba)


def _encode_png_pure(w, h, rgba):
    """PNG encoder thuan Python (zlib) khi khong co PIL."""
    import struct
    import zlib

    def chunk(tag, data):
        body = tag + data
        return (struct.pack(">I", len(data)) + body +
                struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))
    raw = bytearray()
    stride = w * 4
    for row in range(h):
        raw.append(0)
        raw.extend(rgba[row * stride:(row + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) +
            chunk(b"IDAT", zlib.compress(bytes(raw), 6)) +
            chunk(b"IEND", b""))


def _tile_hashes(w, h, rgba, tile=64):
    hashes = {}
    for ty in range(0, h, tile):
        for tx in range(0, w, tile):
            hh = hashlib.sha256()
            for row in range(ty, min(h, ty + tile)):
                s = (row * w + tx) * 4
                hh.update(rgba[s:s + min(tile, w - tx) * 4])
            hashes[f"{tx // tile},{ty // tile}"] = hh.hexdigest()[:16]
    return hashes


def screen_stream_start(config, window_title=None, app=None,
                        max_width=960, jpeg_quality=58,
                        max_bytes=262144, min_interval_ms=250,
                        mask_passwords=True, stream_id=None):
    """Bat phien stream frame-diff (poll de lay khung thay doi)."""
    _require_input(config)
    sid = stream_id or ("stream_" + secrets.token_hex(4))
    _state["streams"][sid] = {
        "id": sid, "active": True, "window_title": window_title,
        "app": app, "max_width": max(160, min(int(max_width), 3840)),
        "jpeg_quality": max(20, min(int(jpeg_quality), 92)),
        "max_bytes": max(16384, min(int(max_bytes), 4194304)),
        "min_interval_ms": max(0, min(int(min_interval_ms), 10000)),
        "mask_passwords": bool(mask_passwords),
        "seq": 0, "last_poll_ms": 0, "prev_tiles": None,
        "prev_size": None, "bytes_sent": 0, "frames_sent": 0,
        "frames_suppressed": 0, "started_ms": _now_ms()}
    return {"ok": True, "stream_id": sid,
            "caps": {k: _state["streams"][sid][k] for k in
                     ("max_width", "jpeg_quality", "max_bytes",
                      "min_interval_ms", "mask_passwords")},
            "note": "Poll bang screen_stream_poll; khung khong doi se "
                    "khong gui anh (change-gated). O mat khau bi che, "
                    "khong doc gia tri."}


def screen_stream_poll(config, stream_id=None, force=False):
    _require_input(config)
    if not stream_id:
        if len(_state["streams"]) == 1:
            stream_id = next(iter(_state["streams"]))
        else:
            raise invalid_args("Can stream_id.")
    st = _state["streams"].get(stream_id)
    if not st or not st["active"]:
        raise MangoError("STREAM_NOT_ACTIVE",
                         f"Stream {stream_id} khong hoat dong.",
                         retryable=False)
    _check_stop_takeover()
    now = _now_ms()
    if not force and now - st["last_poll_ms"] < st["min_interval_ms"]:
        return {"ok": True, "stream_id": stream_id, "throttled": True,
                "changed": False, "seq": st["seq"], "timestamp_ms": now,
                "retry_after_ms": st["min_interval_ms"] -
                (now - st["last_poll_ms"])}
    st["last_poll_ms"] = now
    t0 = time.time()
    w, h, rgba, crop = _capture_rgba(config, st["window_title"], st["app"])
    masked = 0
    if st["mask_passwords"]:
        rects = _password_rects(config, st["window_title"], st["app"])
        rgba, masked = _mask_rects(w, h, rgba, rects, crop)
    w2, h2, rgba2, scale = _downscale(w, h, rgba, st["max_width"])
    tiles = _tile_hashes(w2, h2, rgba2)
    prev = st["prev_tiles"]
    changed_tiles = [k for k, v in tiles.items()
                     if not prev or prev.get(k) != v]
    size_changed = st["prev_size"] != (w2, h2)
    st["seq"] += 1
    base = {"ok": True, "stream_id": stream_id, "seq": st["seq"],
            "timestamp_ms": now, "width": w2, "height": h2,
            "source_width": w, "source_height": h, "scale": round(scale, 4),
            "crop": crop, "masked_password_fields": masked,
            "changed_tiles": changed_tiles,
            "tile_count": len(tiles),
            "capture_ms": round((time.time() - t0) * 1000, 2)}
    if prev is not None and not changed_tiles and not size_changed \
            and not force:
        st["frames_suppressed"] += 1
        return {**base, "changed": False, "image": None,
                "bytes_sent": st["bytes_sent"],
                "frames_sent": st["frames_sent"],
                "frames_suppressed": st["frames_suppressed"]}
    mime, data = _encode_frame(w2, h2, rgba2, st["jpeg_quality"])
    # Bandwidth cap: thu nho/giam chat luong den khi vua.
    cur_w, cur_h, cur_rgba = w2, h2, rgba2
    quality = st["jpeg_quality"]
    while len(data) > st["max_bytes"] and cur_w > 160:
        cur_w, cur_h, cur_rgba, _s = _downscale(
            cur_w, cur_h, cur_rgba, int(cur_w * 0.75))
        quality = max(25, quality - 12)
        mime, data = _encode_frame(cur_w, cur_h, cur_rgba, quality)
    st["prev_tiles"] = tiles
    st["prev_size"] = (w2, h2)
    st["bytes_sent"] += len(data)
    st["frames_sent"] += 1
    record_latency("screen_stream_poll",
                   {"observation_ms": base["capture_ms"]})
    return {**base, "changed": True, "mime_type": mime,
            "width": cur_w, "height": cur_h,
            "image_base64": base64.b64encode(data).decode(),
            "image_bytes": len(data),
            "bytes_sent": st["bytes_sent"],
            "frames_sent": st["frames_sent"],
            "frames_suppressed": st["frames_suppressed"]}


def screen_stream_stop(config=None, stream_id=None):
    if stream_id:
        st = _state["streams"].pop(stream_id, None)
        return {"ok": True, "stopped": stream_id, "existed": bool(st),
                "stats": {k: st[k] for k in
                          ("seq", "bytes_sent", "frames_sent",
                           "frames_suppressed")} if st else None}
    ids = list(_state["streams"].keys())
    _state["streams"] = {}
    return {"ok": True, "stopped": ids}


ASSIST_TOOLS = {
    "assist_status": assist_status,
    "assist_mode_set": assist_mode_set,
    "assist_stop": assist_stop,
    "assist_confirm": assist_confirm,
    "background_action": background_action,
    "guide_marker": guide_marker,
    "dry_run_action": dry_run_action,
    "instant_command": instant_command,
    "command_batch": command_batch,
    "screen_stream_start": screen_stream_start,
    "screen_stream_poll": screen_stream_poll,
    "screen_stream_stop": screen_stream_stop,
    "latency_metrics": latency_metrics,
}
