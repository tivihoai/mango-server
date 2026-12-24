"""Lưu trữ file của Mango Server 1.0.

Mọi dữ liệu Server (registry máy, hash token, audit) lưu thành file trong
thư mục data của Server (mặc định ./data, trên máy ảo là
C:\\MangoMCPServer\\data) để dễ backup bằng cách copy file.

- registry.json : danh sách máy (machine_id, tên, bản, trạng thái...).
- auth.json     : hash mật khẩu quản trị, mã đăng ký, token Agent.
- audit.jsonl   : nhật ký metadata (mỗi dòng 1 sự kiện).

Ghi file theo kiểu nguyên tử (ghi file tạm rồi đổi tên) để không rách file
khi Server bị tắt đột ngột. Dùng khóa threading để tránh 2 luồng ghi đè.

Bền dữ liệu (1.3.0, P0 — vụ mất registry 04-12):
- `_load()` FAIL-CLOSED: file đã tồn tại mà hỏng/không đọc được thì
  Server TỪ CHỐI khởi động (nêu rõ file nào + cách khôi phục) thay vì
  im lặng trả registry rỗng rồi mất hết máy. Chỉ file chưa từng tồn
  tại (lần đầu chạy) mới được dùng mặc định trống.
- Auto-backup: mỗi lần ghi (tối đa 1 bản/giờ/file), copy file hiện tại
  sang `<data_dir>/backup/` với tên có timestamp, giữ bản mới nhất
  của mỗi giờ trong 24 giờ + bản mới nhất của mỗi ngày trong 7 ngày.
  Lỗi backup không bao giờ làm hỏng lần ghi chính.
"""
import calendar
import json
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path


def _utcnow_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# Auto-backup (1.3.0, P0): tối đa 1 bản/giờ/file; giữ 24 bản giờ + 7 bản ngày.
BACKUP_INTERVAL_SECONDS = 3600
BACKUP_KEEP_HOURLY = 24
BACKUP_KEEP_DAILY = 7
_BACKUP_SUFFIX_RE = re.compile(r"(\d{8}T\d{6}Z)$")


class CorruptStoreError(RuntimeError):
    """File dữ liệu đã có nhưng hỏng/không đọc được (1.3.0, P0).

    Server từ chối khởi động với dữ liệu trống thay vì im lặng mất
    hết máy — quản trị viên phải khôi phục file từ data/backup/."""


def backup_data_file(path, backup_dir=None):
    """Sao lưu 1 file dữ liệu sang thư mục backup với tên có timestamp
    (vd registry.json.20261205T010203Z). Trả đường dẫn bản sao, hoặc
    None nếu file nguồn không tồn tại/rỗng. Không raise — lỗi backup
    không bao giờ được làm hỏng thao tác chính."""
    try:
        src = Path(path)
        if not src.exists() or src.stat().st_size == 0:
            return None
        dest_dir = Path(backup_dir) if backup_dir else src.parent / "backup"
        dest_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        dest = dest_dir / f"{src.name}.{stamp}"
        shutil.copyfile(src, dest)
        if os.name != "nt":
            try:
                os.chmod(dest, 0o600)  # backup chua hash token/mat khau
            except OSError:
                pass
        prune_backups(dest_dir, src.name)
        return dest
    except Exception as exc:  # noqa: BLE001 - backup không được làm hỏng save()
        print(f"CANH BAO: khong sao luu duoc {path}: {exc}", file=sys.stderr)
        return None


def prune_backups(backup_dir, base_name: str) -> None:
    """Giữ bản mới nhất của mỗi giờ trong 24 giờ qua + bản mới nhất
    của mỗi ngày trong 7 ngày qua, xóa phần còn lại. File có tên
    không đúng định dạng timestamp thì để yên (không xóa file lạ)."""
    try:
        files = sorted(Path(backup_dir).glob(f"{base_name}.*"))
    except OSError:
        return
    now = time.time()
    keep = set()
    by_hour = {}
    by_day = {}
    for f in files:
        m = _BACKUP_SUFFIX_RE.search(f.name)
        if not m:
            continue
        try:
            ts = calendar.timegm(time.strptime(m.group(1), "%Y%m%dT%H%M%SZ"))
        except ValueError:
            continue
        hour_key = time.strftime("%Y%m%dT%H", time.gmtime(ts))
        day_key = time.strftime("%Y%m%d", time.gmtime(ts))
        if now - ts <= BACKUP_KEEP_HOURLY * 3600:
            if hour_key not in by_hour or ts > by_hour[hour_key][0]:
                by_hour[hour_key] = (ts, f)
        if now - ts <= BACKUP_KEEP_DAILY * 86400:
            if day_key not in by_day or ts > by_day[day_key][0]:
                by_day[day_key] = (ts, f)
    keep.update(f for _, f in by_hour.values())
    keep.update(f for _, f in by_day.values())
    for f in files:
        if f not in keep and _BACKUP_SUFFIX_RE.search(f.name):
            try:
                f.unlink()
            except OSError:
                pass


class JsonStore:
    """Một file JSON: đọc/lười ghi, khóa luồng, ghi nguyên tử."""

    def __init__(self, path, default):
        self.path = Path(path)
        self._default = default
        self._lock = threading.Lock()
        self._last_backup_at = 0.0
        self.data = self._load()

    def _load(self):
        # Chưa từng có file: lần đầu chạy, dùng mặc định trống.
        if not self.path.exists():
            return json.loads(json.dumps(self._default))
        # File đã có mà không đọc được / rỗng / không phải JSON hợp lệ:
        # FAIL-CLOSED (1.3.0, P0) — không bao giờ im lặng trả dữ liệu
        # trống rồi mất hết máy như vụ 04-12.
        try:
            raw = self.path.read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise CorruptStoreError(
                f"Khong doc duoc {self.path}: {exc}. Server tu choi khoi "
                f"dong de tranh mat du lieu — khoi phuc file tu thu muc "
                f"{self.path.parent / 'backup'}.") from exc
        if not raw.strip():
            raise CorruptStoreError(
                f"File {self.path} rong (da ton tai nhung khong co noi "
                f"dung). Server tu choi khoi dong de tranh mat du lieu — "
                f"khoi phuc file tu thu muc {self.path.parent / 'backup'}.")
        try:
            loaded = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise CorruptStoreError(
                f"File {self.path} khong phai JSON hop le ({exc}). Server "
                f"tu choi khoi dong de tranh mat du lieu — khoi phuc file "
                f"tu thu muc {self.path.parent / 'backup'}.") from exc
        if isinstance(loaded, dict) and isinstance(self._default, dict):
            merged = dict(self._default)
            merged.update(loaded)
            return merged
        return loaded

    def save(self):
        with self._lock:
            # Auto-backup (1.3.0, P0): sao lưu bản hiện tại trước khi
            # ghi đè, tối đa 1 bản/giờ/file. Lỗi backup không làm hỏng
            # lần ghi chính.
            now = time.time()
            if now - self._last_backup_at >= BACKUP_INTERVAL_SECONDS:
                if backup_data_file(self.path) is not None:
                    self._last_backup_at = now
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            text = json.dumps(self.data, ensure_ascii=False, indent=1)
            if os.name != "nt":
                # auth/oauth/registry chua hash bi mat: file 0600 ngay
                # tu luc tao tmp (khong co cua so 0644 theo umask).
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                             0o600)
                try:
                    os.write(fd, text.encode("utf-8"))
                finally:
                    os.close(fd)
                try:
                    os.chmod(tmp, 0o600)
                except OSError:
                    pass
            else:
                tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, self.path)

    def get(self, key, default=None):
        with self._lock:
            return self.data.get(key, default)


class AuditLog:
    """Nhật ký metadata (JSONL). Chỉ ghi metadata, KHÔNG ghi tham số đầy
    đủ và KHÔNG ghi bí mật — mọi giá trị nhạy cảm đã được che trước khi
    gọi hàm này (xem security.redact / summarize_args)."""

    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def append(self, event: str, **fields):
        entry = {"ts": _utcnow_iso(), "event": event}
        entry.update(fields)
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                if os.name != "nt":
                    fd = os.open(self.path,
                                 os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                                 0o600)
                    try:
                        os.write(fd, (json.dumps(entry, ensure_ascii=False)
                                      + "\n").encode("utf-8"))
                    finally:
                        os.close(fd)
                else:
                    with self.path.open("a", encoding="utf-8") as f:
                        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception:
            pass  # Audit không bao giờ được làm hỏng thao tác chính

    def read_last(self, limit: int = 200):
        """Đọc tối đa `limit` dòng cuối (mới nhất trước)."""
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except Exception:
            return []
        out = []
        for line in reversed(lines[-limit:]):
            try:
                out.append(json.loads(line))
            except Exception:
                continue
        return out
