"""Bo tool desktop_* cho macOS (2.2.3): tu dong hoa desktop kieu Windows.

Ban Windows dung agent-desktop.exe (Win32 UI Automation + chup man
 hinh co danh nhan). Tren macOS khong co agent-desktop.exe nen bo
nay viet lai bang chinh cac nguyen lieu cua client Mac:

- Phan tu UI: System Events / AppleScript qua core._ui_elements
  (role/title/value + toa do x/y/width/height).
- Chuot / ban phim: CoreGraphics CGEvent qua core.mouse_* / keyboard_*.
- Chup man hinh: `screencapture` qua core._screencapture_png.
- Tim chu tren man hinh: OCR tesseract qua core.find_text_on_screen.

Mo hinh nhan (giong ban Windows): desktop_snapshot / desktop_find
gan so nhan 1..N cho cac phan tu tim duoc va luu vao _DESKTOP_LABELS;
cac tool desktop_click / desktop_type / ... nhan so nhan do de thao
tac. Nhan chi co gia tri den lan snapshot/find ke tiep.

Toa do tra ve luon theo anh chup tra ve (neu anh bi thu nho ve
max_width thi toa do cung duoc co lai theo ti le do).
"""

import os
import shutil
import tempfile
import time

from . import core
from .errors import MangoError, invalid_args

_DESKTOP_LABELS = []


def _desktop_refresh(elements):
    """Gan nhan 1..N cho danh sach phan tu, luu vao cache, tra ve."""
    global _DESKTOP_LABELS
    labelled = []
    for i, el in enumerate(elements or [], start=1):
        item = dict(el or {})
        item["label"] = i
        labelled.append(item)
    _DESKTOP_LABELS = labelled
    return labelled


def _desktop_lookup(label):
    """Tim phan tu theo so nhan trong cache; khong co thi bao loi ro."""
    try:
        want = int(label)
    except (TypeError, ValueError):
        raise invalid_args(f"label phai la so nguyen, nhan duoc: {label!r}")
    for el in _DESKTOP_LABELS:
        if el.get("label") == want:
            return el
    raise MangoError(
        "LABEL_NOT_FOUND",
        f"Khong co phan tu nhan {want} (cache co {len(_DESKTOP_LABELS)} nhan). "
        "Chay lai desktop_snapshot hoac desktop_find de gan nhan moi.",
        retryable=True)


def _desktop_center(el):
    """Tam phan tu (x, y). Phan tu khong co kich thuoc thi bao loi ro."""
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
    return x + w // 2, y + h // 2


def _desktop_find_elements(config, text, window_title=None):
    """Tim phan tu theo chu: truoc bang Accessibility, neu khong thay
    thi thu OCR toan man hinh (can tesseract + quyen Screen Recording)."""
    needle = (text or "").strip().lower()
    if not needle:
        raise invalid_args("text rong.")
    found = []
    for el in core._ui_elements(window_title):
        hay = ((el.get("title", "") or "") + " " +
               (el.get("value", "") or "")).lower()
        if needle in hay:
            found.append(el)
    if found:
        return found
    try:
        ocr = core.find_text_on_screen(config, text)
    except MangoError:
        return []
    if ocr.get("found"):
        return [{"role": "text", "title": ocr.get("text", text),
                 "value": "", "x": ocr.get("x", 0), "y": ocr.get("y", 0),
                 "width": ocr.get("width", 0), "height": ocr.get("height", 0)}]
    return []


def _desktop_frontmost_app():
    """Ten app dang frontmost (best-effort, tra '' neu khong doc duoc)."""
    try:
        out = core._osascript(
            'tell application "System Events" to get name of first '
            'process whose frontmost is true', timeout=10)
        return (out or "").strip()
    except Exception:
        return ""


def desktop_status(config):
    """Trang thai bo desktop macOS: nhan dang cache, cong cu ho tro."""
    core.require(config, "input")
    displays = 0
    try:
        displays = len(core.display_inventory(config).get("displays", []))
    except Exception:
        displays = 0
    return {
        "ok": True,
        "engine": "macOS AX + CGEvent",
        "labels_cached": len(_DESKTOP_LABELS),
        "frontmost_app": _desktop_frontmost_app(),
        "displays": displays,
        "tesseract_available": bool(shutil.which("tesseract")),
        "displayplacer_available": bool(shutil.which("displayplacer")),
        "note": "Nhan (label) chi co gia tri den lan desktop_snapshot / "
                "desktop_find ke tiep.",
    }


def desktop_snapshot(config, annotate: bool = True, window_title: str = None,
                     max_width: int = 1280):
    """Chup man hinh + gan nhan cho phan tu UI cua cua so (mac dinh:
    cua so dang focus). Tra anh PNG base64 + danh sach nhan kem toa do
    theo dung kich thuoc anh tra ve."""
    core.require(config, "input")
    path = core._screencapture_png()
    try:
        sw, sh = core._png_size(path)
        result = core._image_result_png(path, "desktop_snapshot")
        width, height = result["width"], result["height"]
        # Thu nho anh ve max_width bang sips (giong core.snapshot) va
        # co toa do phan tu theo cung ti le, de nhan khop anh tra ve.
        if max_width and width > int(max_width):
            fd, small = tempfile.mkstemp(suffix=".png", prefix="mango-shot-")
            os.close(fd)
            try:
                rc, _o, _e = core._run(
                    ["sips", "-Z", str(int(max_width)), path, "--out", small],
                    timeout=30)
                if rc == 0 and os.path.exists(small):
                    result = core._image_result_png(small, "desktop_snapshot")
                    width, height = result["width"], result["height"]
            finally:
                try:
                    os.unlink(small)
                except OSError:
                    pass
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    scale = (width / sw) if sw else 1.0
    elements = []
    try:
        elements = core._ui_elements(window_title)
    except MangoError:
        elements = []
    scaled = []
    for el in elements:
        item = dict(el)
        try:
            item["x"] = int(round(int(item.get("x", 0) or 0) * scale))
            item["y"] = int(round(int(item.get("y", 0) or 0) * scale))
            item["width"] = int(round(int(item.get("width", 0) or 0) * scale))
            item["height"] = int(round(int(item.get("height", 0) or 0) * scale))
        except (TypeError, ValueError):
            continue
        scaled.append(item)
    labels = _desktop_refresh(scaled)
    result.update({"labels": labels, "count": len(labels),
                   "screen_width": sw, "screen_height": sh})
    return result


def desktop_find(config, text: str, window_title: str = None,
                 max_results: int = 20):
    """Tim phan tu UI theo chu (Accessibility, roi OCR), gan nhan."""
    core.require(config, "input")
    matches = _desktop_find_elements(config, text, window_title)
    labels = _desktop_refresh(matches[:max(1, int(max_results))])
    return {"found": bool(labels), "text": text, "labels": labels,
            "count": len(labels)}


def desktop_get(config, label):
    """Lay thong tin phan tu theo so nhan (tu lan snapshot/find truoc)."""
    core.require(config, "input")
    return {"label": int(label), "element": _desktop_lookup(label)}


def desktop_click(config, label, button: str = "left", clicks: int = 1):
    """Click phan tu theo so nhan."""
    core.require(config, "input")
    el = _desktop_lookup(label)
    x, y = _desktop_center(el)
    core.mouse_click(config, x, y, button, clicks)
    return {"ok": True, "label": int(label), "x": x, "y": y,
            "button": button, "clicks": int(clicks)}


def desktop_double_click(config, label):
    """Double-click phan tu theo so nhan."""
    return desktop_click(config, label, "left", 2)


def desktop_right_click(config, label):
    """Right-click phan tu theo so nhan."""
    return desktop_click(config, label, "right", 1)


def desktop_type(config, label, text: str, submit: bool = False):
    """Click phan tu roi go chu (submit=True thi Enter sau khi go)."""
    core.require(config, "input")
    el = _desktop_lookup(label)
    x, y = _desktop_center(el)
    core.mouse_click(config, x, y, "left", 1)
    core.keyboard_type(config, text)
    if submit:
        core.keyboard_hotkey(config, ["return"])
    return {"ok": True, "label": int(label), "chars": len(text or ""),
            "submit": bool(submit)}


def desktop_set_value(config, label, value):
    """Click phan tu, chon het (Cmd+A) roi go gia tri moi."""
    core.require(config, "input")
    el = _desktop_lookup(label)
    x, y = _desktop_center(el)
    core.mouse_click(config, x, y, "left", 1)
    core.keyboard_hotkey(config, ["command", "a"])
    core.keyboard_type(config, str(value))
    return {"ok": True, "label": int(label)}


def desktop_clear(config, label):
    """Click phan tu, chon het (Cmd+A) roi xoa (Delete)."""
    core.require(config, "input")
    el = _desktop_lookup(label)
    x, y = _desktop_center(el)
    core.mouse_click(config, x, y, "left", 1)
    core.keyboard_hotkey(config, ["command", "a"])
    core.keyboard_hotkey(config, ["delete"])
    return {"ok": True, "label": int(label)}


def desktop_select(config, label, option: str = None):
    """Click phan tu (vd dropdown); neu co option thi click lua chon
    co chu do sau khi mo dropdown."""
    core.require(config, "input")
    el = _desktop_lookup(label)
    x, y = _desktop_center(el)
    core.mouse_click(config, x, y, "left", 1)
    if option:
        time.sleep(0.5)
        matches = _desktop_find_elements(config, option)
        if not matches:
            raise MangoError("OPTION_NOT_FOUND",
                             f"Khong tim thay lua chon '{option}'.",
                             retryable=True)
        ox, oy = _desktop_center(matches[0])
        core.mouse_click(config, ox, oy, "left", 1)
        return {"ok": True, "label": int(label), "option": option,
                "option_clicked": True}
    return {"ok": True, "label": int(label), "option_clicked": False}


def desktop_toggle(config, label):
    """Click phan tu kieu checkbox/toggle theo so nhan."""
    return desktop_click(config, label, "left", 1)


def desktop_scroll(config, x: int = None, y: int = None, clicks: int = 1):
    """Cuon tai vi tri (x, y); khong cho toa do thi cuon tai cho chuot."""
    core.require(config, "input")
    if x is not None and y is not None:
        return core.scroll_at(config, int(x), int(y), int(clicks))
    return core.mouse_scroll(config, int(clicks))


def desktop_press(config, key: str):
    """Nhan 1 phim ('enter', 'tab', 'escape', ...) hoac to hop
    ('command+l', 'command+s')."""
    core.require(config, "input")
    key = (key or "").strip()
    if not key:
        raise invalid_args("key rong.")
    if "+" in key:
        return core.send_keys(config, key)
    return core.keyboard_hotkey(config, [key])


def desktop_launch(config, executable: str, args: list = None):
    """Mo ung dung (giong launch_application)."""
    return core.launch_application(config, executable, args=args)


def desktop_list_apps(config):
    """Liet ke app co giao dien dang chay."""
    core.require(config, "input")
    script = ("tell application \"System Events\"\n"
              "  set AppleScript's text item delimiters to linefeed\n"
              "  return (name of every process whose background only "
              "is false) as string\n"
              "end tell")
    out = core._osascript(script, timeout=15)
    apps = [{"app": line.strip()} for line in out.splitlines()
            if line.strip()]
    return {"apps": apps, "count": len(apps)}


def desktop_list_windows(config):
    """Liet ke cua so dang mo (giong list_windows)."""
    return core.list_windows(config)


def desktop_focus_window(config, title_contains: str):
    """Dua cua so chua title_contains len truoc."""
    return core.focus_window(config, title_contains)


def desktop_wait(config, title_contains: str = None, text: str = None,
                 timeout_seconds: float = 10.0):
    """Doi cua so (title_contains) hoac phan tu co chu (text) xuat hien."""
    core.require(config, "input")
    if title_contains:
        return core.wait_for_window(config, title_contains,
                                    float(timeout_seconds))
    if text:
        deadline = time.time() + float(timeout_seconds)
        while True:
            matches = _desktop_find_elements(config, text)
            if matches:
                labels = _desktop_refresh(matches)
                return {"found": True, "text": text, "labels": labels,
                        "count": len(labels)}
            if time.time() >= deadline:
                return {"found": False, "text": text}
            time.sleep(0.5)
    raise invalid_args("Can title_contains hoac text.")


def desktop_clipboard_get(config):
    """Doc clipboard (giong clipboard_get_text)."""
    return core.clipboard_get_text(config)


def desktop_clipboard_set(config, text: str):
    """Ghi clipboard (giong clipboard_set_text)."""
    return core.clipboard_set_text(config, text)
