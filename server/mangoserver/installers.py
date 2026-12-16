"""Kho file cài đặt của Mango Server (trang Tải về).

Khác với kho gói nâng cấp (`packages.py`, chứa zip/APK để client tự
nâng cấp qua /api/packages/{version}/download): kho này chứa file cài
đặt tay — Setup .exe Windows (bản chuẩn + CustomHost), file Server
(.exe / .zip) — để Quản trị viên tải về từ trình duyệt, không cần tìm
file cài nữa. File chỉ phục vụ qua phiên dashboard quản trị, không
dính tới cơ chế nâng cấp tự động của client.

Metadata trong `data/installers.json` (JsonStore, key "installers"):
  {filename: {name, kind, size, sha256, created_at, note}}
`kind` là "client" (Client Windows) | "server" (Server) | "other".
"""
import os
from pathlib import Path


def valid_installer_name(name: str) -> bool:
    """Tên file hợp lệ: không rỗng, không chứa .. / \\ (chống thoát
    khỏi thư mục kho)."""
    if not name:
        return False
    return ".." not in name and "/" not in name and "\\" not in name


class InstallerStore:
    """Kho file cài đặt: metadata trong JsonStore + file trong thư mục
    `installers_dir` (mặc định `<data_dir>/installers`)."""

    def __init__(self, store, installers_dir):
        self.store = store
        self.installers_dir = Path(installers_dir)

    def _items(self):
        return self.store.data.setdefault("installers", {})

    def list(self):
        """Danh sách file, xếp theo tên."""
        return sorted(self._items().values(),
                      key=lambda r: str(r.get("name", "")))

    def get(self, name: str):
        if not name:
            return None
        return self._items().get(str(name))

    def add(self, record: dict):
        """Thêm/cập nhật metadata 1 file. Trả bản ghi đã lưu."""
        name = str(record["name"])
        self._items()[name] = dict(record)
        self.store.save()
        return self._items()[name]

    def delete(self, name: str) -> bool:
        """Xóa metadata + file. Trả False nếu tên không hợp lệ hoặc
        không có file."""
        if not valid_installer_name(str(name)):
            return False
        rec = self._items().pop(str(name), None)
        if rec is None:
            return False
        try:
            os.remove(self.installers_dir / str(rec.get("name", "")))
        except OSError:
            pass
        self.store.save()
        return True

    def file_path(self, name: str):
        """Đường dẫn file, hoặc None nếu tên không hợp lệ / không có
        file."""
        if not valid_installer_name(str(name)):
            return None
        rec = self.get(name)
        if not rec:
            return None
        return self.installers_dir / str(rec.get("name", ""))
