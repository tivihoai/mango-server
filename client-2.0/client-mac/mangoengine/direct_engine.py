"""DirectEngine macOS — goi thang engine trong cung process.

Giong ban Windows (mangoengine/direct_engine.py): cung phuong thuc
call_tool(name, args) de ServerLink khong phai doi, nhung goi thang
ham core/server_tools trong process.

Khac ban Windows:
- Khong co session 0 / SYSTEM, khong co GUI agent qua IPC: moi tool
  chay truc tiep trong process (client chay bang launchd user agent).
- Khong co desktop.py (agent-desktop.exe): 21 tool desktop_* da co ban that tren macOS tu 2.2.3 (xem desktop_mac.py, import vao core.py)., tra PLATFORM_UNSUPPORTED ro rang.
- CURRENT_AUTH khong ton tai tren macOS (khong co MCP client): chi
  con cong quyen may (config.permission) trong core.require().

Phan quyen 2 lop (giong Windows):
- Server scope (allowed_tools) do ServerLink kiem tra truoc khi goi.
- Cong quyen may (config.permission) do core.require() kiem tra trong ham.
"""
import threading

from mangoengine import assist, core, server_tools


def build_dispatch_table():
    """Bang dispatch cho tool macOS: ten -> ham (core/server_tools).

    Lay tat ca ham public trong core + server_tools co the goi duoc;
    ServerLink da gioi han bang allowed_tools. Kiem tra CONTROL_TOOLS
    phai du (fail-fast nhu ban Windows)."""
    table = {}
    missing = []
    candidates = set()
    for mod in (core, server_tools):
        for name in dir(mod):
            if not name.startswith("_"):
                candidates.add(name)
    for name in sorted(candidates):
        fn = getattr(core, name, None) or getattr(server_tools, name, None)
        if callable(fn):
            table[name] = fn
    table.update(assist.ASSIST_TOOLS)
    for name in sorted(core.CONTROL_TOOLS):
        fn = (getattr(core, name, None)
              or getattr(server_tools, name, None)
              or assist.ASSIST_TOOLS.get(name))
        if fn is None:
            missing.append(name)
    if missing:
        raise RuntimeError(
            "DirectEngine: thieu ham thuc thi cho tool: %s" % ", ".join(missing)
        )
    return table


class DirectEngine:
    """Engine goi truc tiep trong process."""

    def __init__(self, config):
        self.config = config
        self._table = build_dispatch_table()
        # Lock tuan tu cho tool dieu khien: 1 lenh dieu khien chay cung
        # luc, tranh 2 thao tac chuot/phim chong cheo nhau.
        self._control_lock = threading.Lock()

    def initialize(self):
        """Tuong thich LocalMcpClient.initialize(): khong can bat tay."""
        return True

    def list_tools(self):
        """Ten cac tool co the goi (de ServerLink bao cao)."""
        return sorted(self._table.keys())

    def call_tool(self, name, args):
        """Goi tool bang ten, tra ket qua dang MCP envelope.

        Tra ve dung dinh dang LocalMcpClient tra ({"content": [{"text":
        "<json>"}]}) de ServerLink + Server khong phai doi gi. Loi tra
        {"isError": True, ...} de execute_call nhan ra.
        """
        import json

        from mangoengine.errors import MangoError

        fn = self._table.get(name)
        if fn is None:
            return {"isError": True, "content": [{
                "type": "text",
                "text": json.dumps({"error": "UNKNOWN_TOOL",
                                    "message": "DirectEngine: khong co tool '%s'" % name},
                                   ensure_ascii=False)}]}
        args = dict(args or {})
        _lat = args.pop("_latency", None)
        if name in ("background_action", "instant_command",
                    "command_batch") and _lat:
            args["_latency"] = _lat
        import time as _time
        _t0 = _time.time()
        try:
            assist.enforce_legacy(name)
        except MangoError as exc:
            return {"isError": True, "content": [{
                "type": "text",
                "text": json.dumps(exc.to_dict(), ensure_ascii=False)}]}
        self._last_dispatch_ms = (_time.time() - _t0) * 1000
        try:
            if name in core.CONTROL_TOOLS:
                with self._control_lock:
                    result = fn(self.config, **args)
            else:
                result = fn(self.config, **args)
        except MangoError as exc:
            return {"isError": True, "content": [{
                "type": "text",
                "text": json.dumps(exc.to_dict(), ensure_ascii=False)}]}
        except Exception as exc:
            return {"isError": True, "content": [{
                "type": "text",
                "text": json.dumps({"error": "TOOL_ERROR", "message": str(exc)},
                                   ensure_ascii=False)}]}
        try:
            assist.record_latency(name, {**(_lat or {}),
                "dispatch_ms": getattr(self, "_last_dispatch_ms", 0),
                "app_ms": (_time.time() - _t0) * 1000})
        except Exception:
            pass
        return {"content": [{
            "type": "text",
            "text": json.dumps(result, ensure_ascii=False, default=str)}]}
