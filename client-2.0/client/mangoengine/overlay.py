"""Lớp phủ hiển thị trên màn hình (overlay) của MangoMCP — ON-DEMAND.

Từ Windows Client 2.3.3, MangoOverlay.exe KHÔNG còn thường trú:
- Không có "viên trạng thái" (pill) / tray / process khi máy idle.
- Chỉ khởi động khi thật sự cần vẽ: busy thủ công (set_busy_overlay),
  thông báo (notify_on_screen) hoặc marker guide/dry-run.
- Hết busy/toast/marker + một khoảng grace ngắn thì companion tự thoát
  (state ``shutdown`` cho bản C# mới, kèm terminate từ Python để bản
  exe cũ trong stack tích hợp cũng không ở lại).
- ``pulse()`` từ các tool thao tác thường (core/background/instant/
  stream) KHÔNG spawn overlay; nó chỉ kéo dài busy nếu overlay đã
  đang hiện vì một phiên busy rõ ràng.

``bind(config)`` chỉ ghi nhớ đường dẫn state/exe, không spawn.
``ensure_running()`` mới spawn. ``start(config)`` giữ tương thích:
bind + ensure (chỉ gọi khi thật sự muốn hiện overlay).

Mọi lỗi của overlay đều bị nuốt: lớp hiển thị không bao giờ được phép
làm hỏng tool chính.
"""

from __future__ import annotations

import getpass
import json
import os
import subprocess
import threading
import time
from pathlib import Path

from . import backend

_lock = threading.Lock()
_state = {"busy_until": 0, "message": "", "toast": "", "toast_until": 0,
          "marker": None, "visible": False, "shutdown": False}
_suppressed = False

_state_path: Path | None = None
_exe_path: Path | None = None
_bound = False
_started = False
_proc = None
_last_write = 0.0
_idle_timer: threading.Timer | None = None


def _grace_seconds() -> float:
    try:
        return max(0.0, float(os.environ.get(
            "MANGO_OVERLAY_IDLE_GRACE_SECONDS", "3")))
    except Exception:
        return 3.0


def _enabled() -> bool:
    return backend.IS_WINDOWS and os.environ.get("MANGO_MCP_OVERLAY", "1") != "0"


def _active_until_locked() -> float:
    until = 0.0
    for key in ("busy_until", "toast_until"):
        try:
            until = max(until, float(_state.get(key) or 0))
        except Exception:
            pass
    marker = _state.get("marker")
    if isinstance(marker, dict):
        try:
            until = max(until, float(marker.get("until") or 0))
        except Exception:
            pass
    return until


def _is_active_locked(now: float | None = None) -> bool:
    return _active_until_locked() > (time.time() if now is None else now)


def _refresh_visible_locked() -> None:
    _state["visible"] = _is_active_locked() and not _state.get("shutdown")


def set_suppressed(suppressed: bool):
    """Nén overlay khi khóa máy: xóa trạng thái + dừng companion ngay."""
    global _suppressed
    _suppressed = bool(suppressed)
    if _suppressed:
        with _lock:
            _state["busy_until"] = 0
            _state["message"] = ""
            _state["toast"] = ""
            _state["toast_until"] = 0
            _state["marker"] = None
            _refresh_visible_locked()
        _write(force=True)
        stop()


def is_suppressed():
    return _suppressed


def bind(config) -> dict:
    """Ghi nhớ đường dẫn state/exe. KHÔNG spawn, không pill.

    Dọn companion cũ còn sót (bản thường trú trước 2.3.3 sau upgrade)
    để idle thật sự không có process overlay.
    """
    global _state_path, _exe_path, _bound
    if not _enabled():
        return {"enabled": False, "bound": False,
                "reason": "not_windows_or_disabled"}
    try:
        app_dir = Path(config.base_dir).resolve()
    except Exception:
        app_dir = Path.cwd()
    with _lock:
        _state_path = app_dir / "overlay_state.json"
        _exe_path = app_dir / "MangoOverlay.exe"
        if not _exe_path.exists() and (app_dir / "bin" / "MangoOverlay.exe").exists():
            _exe_path = app_dir / "bin" / "MangoOverlay.exe"
        _bound = True
        _state.update({"busy_until": 0, "message": "", "toast": "",
                       "toast_until": 0, "marker": None,
                       "visible": False, "shutdown": True})
    _write(force=True)
    _terminate_companions()
    return {"enabled": True, "bound": True, "running": _is_running(),
            "on_demand": True, "exe": str(_exe_path)}


def ensure_running(config=None) -> dict:
    """Spawn MangoOverlay.exe nếu chưa chạy. Chỉ gọi khi cần vẽ."""
    global _started, _proc
    if config is not None and not _bound:
        bind(config)
    if not _enabled():
        return {"enabled": False, "running": False,
                "reason": "not_windows_or_disabled"}
    if not _bound:
        return {"enabled": True, "running": False, "reason": "not_bound"}
    with _lock:
        _state["shutdown"] = False
        _refresh_visible_locked()
    _write(force=True)
    if _is_running():
        _started = True
        return {"enabled": True, "running": True, "exe": str(_exe_path)}
    if _exe_path is None or not _exe_path.exists():
        return {"enabled": True, "running": False,
                "reason": "exe_not_found", "exe": str(_exe_path)}
    try:
        _proc = subprocess.Popen(
            [str(_exe_path), str(_state_path)],
            cwd=str(_state_path.parent),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        _started = True
        return {"enabled": True, "running": True, "exe": str(_exe_path)}
    except Exception as exc:
        return {"enabled": True, "running": False, "reason": str(exc)[:200]}


def start(config) -> dict:
    """Tương thích cũ: bind + ensure. KHÔNG dùng cho khởi động eager."""
    info = bind(config)
    if not info.get("enabled"):
        return info
    return ensure_running()


def _companions():
    found = []
    try:
        import psutil
    except Exception:
        return found
    try:
        me = getpass.getuser().lower()
    except Exception:
        me = ""
    for proc in psutil.process_iter():
        try:
            if (proc.name() or "").lower() != "mangooverlay.exe":
                continue
            if me:
                try:
                    user = (proc.username() or "").lower()
                except Exception:
                    user = ""
                if user and user.rsplit("\\", 1)[-1] != me.rsplit("\\", 1)[-1]:
                    continue
            found.append(proc)
        except Exception:
            continue
    return found


def _is_running() -> bool:
    global _started
    if _proc is not None and _proc.poll() is None:
        return True
    running = bool(_companions())
    if not running:
        _started = False
    return running


def _terminate_companions() -> None:
    global _started, _proc
    if _proc is not None:
        try:
            if _proc.poll() is None:
                _proc.terminate()
        except Exception:
            pass
        _proc = None
    for proc in _companions():
        try:
            proc.terminate()
        except Exception:
            pass
    _started = False


def stop() -> dict:
    """Dừng companion: state shutdown (C# mới tự thoát) + terminate
    để exe cũ cũng không ở lại. Idle sau stop = không process/pill."""
    global _idle_timer
    if _idle_timer is not None:
        _idle_timer.cancel()
        _idle_timer = None
    with _lock:
        _state["visible"] = False
        _state["shutdown"] = True
    _write(force=True)
    _terminate_companions()
    return {"ok": True, "running": _is_running()}


def _schedule_idle_stop() -> None:
    global _idle_timer
    if _idle_timer is not None:
        _idle_timer.cancel()
        _idle_timer = None
    with _lock:
        until = _active_until_locked()
    delay = max(0.0, until - time.time()) + _grace_seconds()
    timer = threading.Timer(delay, _idle_stop_if_expired)
    timer.daemon = True
    _idle_timer = timer
    timer.start()


def _idle_stop_if_expired() -> None:
    with _lock:
        if _is_active_locked():
            reschedule = True
        else:
            _state["marker"] = None
            _state["toast"] = ""
            _state["toast_until"] = 0
            if _state["busy_until"] <= time.time():
                _state["busy_until"] = 0
                _state["message"] = ""
            reschedule = False
    if reschedule:
        _schedule_idle_stop()
    else:
        stop()


def _write(force: bool = False) -> None:
    global _last_write
    if _state_path is None:
        return
    now = time.time()
    if not force and now - _last_write < 0.4:
        return
    _last_write = now
    try:
        with _lock:
            _refresh_visible_locked()
            payload = dict(_state)
        tmp = _state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, _state_path)
    except Exception:
        pass


def pulse(seconds: float = 3.0) -> None:
    """Nhịp tool thường: KHÔNG spawn overlay. Chỉ kéo dài busy nếu
    companion đã đang hiện vì phiên busy rõ ràng."""
    if _suppressed or not _bound:
        return
    try:
        if not _is_running():
            return
        with _lock:
            if not _is_active_locked():
                return
            new_until = time.time() + seconds
            if new_until > _state["busy_until"]:
                _state["busy_until"] = int(new_until)
        _write(force=True)
        _schedule_idle_stop()
    except Exception:
        pass


def set_busy(active: bool, message: str = "") -> dict:
    """Busy thủ công: bật thì spawn on-demand, tắt thì tự thoát sau grace."""
    if _suppressed and active:
        return {"ok": False, "reason": "lock_suppressed"}
    if not _bound:
        return {"ok": False, "reason": "overlay_not_bound",
                "overlay": status()}
    if active:
        info = ensure_running()
        if not info.get("running"):
            return {"ok": False, "overlay": info}
    with _lock:
        _state["busy_until"] = int(time.time()) + 3600 if active else 0
        if message:
            _state["message"] = message
        elif not active:
            _state["message"] = ""
    _write(force=True)
    _schedule_idle_stop()
    return {"ok": True, "busy": active, "running": _is_running()}


def notify(text: str, seconds: int = 5) -> dict:
    """Thông báo ngắn: spawn on-demand, tự thoát sau khi hết."""
    if _suppressed:
        return {"ok": False, "reason": "lock_suppressed"}
    if not _bound:
        return {"ok": False, "reason": "overlay_not_bound"}
    info = ensure_running()
    if not info.get("running"):
        return {"ok": False, "reason": "overlay_not_running",
                "overlay": info}
    with _lock:
        _state["toast"] = text
        _state["toast_until"] = int(time.time()) + max(1, seconds)
    _write(force=True)
    _schedule_idle_stop()
    return {"ok": True, "seconds": seconds, "running": True}


def status() -> dict:
    running = _is_running() if _bound else False
    with _lock:
        active = _is_active_locked()
        busy = _state["busy_until"] > time.time()
        marker = _state.get("marker")
    return {
        "enabled": _enabled(),
        "bound": _bound,
        "on_demand": True,
        "started": running,
        "running": running,
        "visible": bool(running and active),
        "active": active,
        "busy": busy,
        "marker": marker if active else None,
        "suppressed": _suppressed,
    }


def set_marker(marker) -> dict:
    """Guide/dry-run marker: spawn on-demand khi có marker; xóa thì
    companion tự thoát sau grace nếu không còn gì để vẽ."""
    if _suppressed and marker:
        return {"ok": False, "rendered": False, "reason": "lock_suppressed"}
    if not _bound:
        return {"ok": False, "rendered": False,
                "reason": "overlay_not_bound"}
    if marker:
        info = ensure_running()
        if not info.get("running"):
            return {"ok": False, "rendered": False,
                    "reason": "overlay_not_running", "overlay": info}
    with _lock:
        _state["marker"] = marker
    _write(force=True)
    _schedule_idle_stop()
    if marker:
        return {"ok": True, "rendered": True,
                "method": "MangoOverlay marker", "marker": marker,
                "running": True}
    return {"ok": True, "rendered": False, "cleared": True,
            "running": _is_running()}
