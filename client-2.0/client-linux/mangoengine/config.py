"""Cau hinh engine Linux (file server-client.json, dung chung voi
mangoclient.config).

Ban rut gon cua mangoengine/config.py tren Windows: chi giu nhung gi
engine Linux that su dung — cong quyen (permissions), allowlist mo
ung dung, che do khoa (chi doc trang thai), duong dan audit log.
Khong co: mat khau Windows, auto-logon, users Windows, tunnel (da go),
master password, MCP client scopes — tat ca deu la khai niem Windows /
MangoMCP cu, khong ton tai tren Linux.

File cau hinh la file DUY NHAT cua client Linux, nam o
~/.config/MangoClient/server-client.json (XDG standard).
Xem server-client.example.json.
"""
import json
import os
from pathlib import Path

PERMISSION_GROUPS = ("input", "files_read", "files_write", "clipboard",
                     "admin")

DEFAULT_CONFIG = {
    "permissions": {
        "input": True,
        "files_read": True,
        "files_write": True,
        "clipboard": False,
        "admin": True,
    },
    # App duoc mo chi voi quyen input (ngoai danh sach nay can admin).
    # Ten app Linux (khong phan biet hoa/thuong): ten lenh trong PATH
    # hoac ten file .desktop khong co duoi, vd "firefox", "gedit".
    "launch_allowlist": ["firefox", "gedit", "gnome-text-editor",
                         "gnome-calculator", "nautilus", "files"],
    "lock": {
        "enabled": False,
        "screen_mode": "visible",
        "pause_minutes": 15,
        "password_sha256": "",
    },
    "users": [],
    "audit_log": "",
}


def _merge(base, override):
    out = json.loads(json.dumps(base))
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k].update(v)
        else:
            out[k] = v
    return out


class Config:
    def __init__(self, data, base_dir, path=None):
        self.data = data
        self.base_dir = Path(base_dir)
        self.path = Path(path) if path else None
        self._mtime = self.path.stat().st_mtime if self.path and self.path.exists() else 0

    @classmethod
    def load_from(cls, path):
        """Nap config tu 1 file cu the (server-client.json hop nhat).
        Gop voi DEFAULT_CONFIG; neu file chua co thi dung mac dinh va
        ghi duong dan de save() ghi lai dung cho."""
        p = Path(path)
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8-sig"))
            return cls(_merge(DEFAULT_CONFIG, data), p.parent, p)
        return cls(json.loads(json.dumps(DEFAULT_CONFIG)), p.parent, p)

    def save(self):
        """Ghi cau hinh hien tai xuong file JSON (neu biet duong dan)."""
        if self.path is None:
            return False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        tmp.replace(self.path)
        return True

    def reload_if_changed(self):
        """Nap lai file neu co ai sua ben ngoai (best-effort)."""
        if self.path is None or not self.path.exists():
            return False
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            return False
        if mtime == self._mtime:
            return False
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception:
            return False
        self.data = _merge(DEFAULT_CONFIG, data)
        self._mtime = mtime
        return True

    # ----- Cong quyen + allowlist -----

    def permission(self, group):
        return bool(self.data.get("permissions", {}).get(group, False))

    def set_permission(self, group, value):
        if group not in PERMISSION_GROUPS:
            raise ValueError(f"Nhom quyen la: {group}")
        self.data.setdefault("permissions", {})[group] = bool(value)
        self.save()

    def launch_allowlist(self):
        return [x.lower() for x in self.data.get("launch_allowlist", [])]

    def set_allowlist(self, items):
        cleaned = []
        for item in items:
            item = str(item).strip()
            if item and item not in cleaned:
                cleaned.append(item)
        self.data["launch_allowlist"] = cleaned
        self.save()

    # ----- Che do khoa (Linux: chi doc trang thai, khong khoa that) -----

    def lock_settings(self):
        data = self.data.get("lock", {}) or {}
        return {
            "enabled": bool(data.get("enabled", False)),
            "password_set": bool(data.get("password_sha256", "")),
            "pause_minutes": data.get("pause_minutes", 15),
            "screen_mode": data.get("screen_mode", "visible"),
        }

    # ----- Audit log + danh sach client (tuong thich mango_status) -----

    def audit_log_path(self):
        p = Path(self.data.get("audit_log", "") or "")
        if not p.is_absolute():
            p = self.base_dir / p if str(p) else self.base_dir / "logs" / "audit.jsonl"
        return p

    def clients(self):
        return []

    def client_public(self, c):
        return {}
