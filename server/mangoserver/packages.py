"""Kho gói nâng cấp Client của Mango Server 1.1 (§4.1), ký số từ 1.2.2.

Thư mục `data/packages/` chứa file zip gói client. Metadata trong
`data/packages.json` (JsonStore, key "packages"):
  {version: {version, filename, sha256, size, requires_restart,
             created_at, note, signature}}

Chữ ký (1.2.2): gói zip được ký bằng Ed25519 (thư viện `cryptography`,
xem requirements-server.txt) lúc upload. Client verify chữ ký bằng
khóa công khai lấy từ server (lần đầu: TOFU — tin khóa lấy qua HTTPS
lần đầu, rồi pin lại; lần sau phải khớp khóa đã pin) TRƯỚC khi áp
dụng gói. Chữ ký ký trên: sha256(zip) + version, để không gắn chữ ký
của bản này cho bản khác.

Khóa ký: file `data/signing_key.pem` (khóa riêng, chỉ server đọc được).
Nếu chưa có, tự tạo lần đầu khi server cần ký. KHÔNG commit file này
lên git; mất khóa riêng = phải tạo khóa mới và client pin lại từ đầu.

Giới hạn: TOFU không chống được MITM ngay lần đầu (phải qua HTTPS và
tin CA); Ed25519 chỉ chứng minh gói do server ký, không chứng minh
nội dung gói an toàn — admin vẫn phải kiểm tra zip trước khi upload.
"""
import base64
import hashlib
import os
from pathlib import Path


def signed_payload(version: str, sha256_hex: str) -> bytes:
    """Dữ liệu được ký: version + sha256 của zip (không ký riêng hash
    để chữ ký không gắn được cho bản khác)."""
    return f"mango-package-v1:{version}:{sha256_hex}".encode("utf-8")


class PackageSigner:
    """Ký/verify gói nâng cấp bằng Ed25519 (thư viện `cryptography`).

    Khóa riêng lưu ở `key_path` (PEM, tự tạo nếu chưa có). Khóa công
    khai (PEM) trả qua `public_key_pem()` để dashboard/client lấy."""

    def __init__(self, key_path):
        self.key_path = Path(key_path)
        self._private_key = None

    def _load_or_create(self):
        if self._private_key is not None:
            return self._private_key
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ed25519
        if self.key_path.exists():
            data = self.key_path.read_bytes()
            self._private_key = serialization.load_pem_private_key(data, password=None)
        else:
            self._private_key = ed25519.Ed25519PrivateKey.generate()
            self.key_path.parent.mkdir(parents=True, exist_ok=True)
            pem = self._private_key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption())
            self.key_path.write_bytes(pem)
            try:
                os.chmod(self.key_path, 0o600)
            except OSError:
                pass
        return self._private_key

    def public_key_pem(self) -> str:
        """Khóa công khai dạng PEM (đưa lên dashboard/API cho client lấy)."""
        from cryptography.hazmat.primitives import serialization
        key = self._load_or_create()
        return key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo).decode("ascii")

    def sign(self, version: str, sha256_hex: str) -> str:
        """Ký gói: trả chữ ký base64."""
        key = self._load_or_create()
        sig = key.sign(signed_payload(version, sha256_hex))
        return base64.b64encode(sig).decode("ascii")

    @staticmethod
    def verify(public_key_pem: str, version: str, sha256_hex: str,
               signature_b64: str) -> bool:
        """Kiểm tra chữ ký (dùng phía client hoặc test)."""
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.exceptions import InvalidSignature
            key = serialization.load_pem_public_key(
                public_key_pem.encode("ascii"))
            key.verify(base64.b64decode(signature_b64),
                       signed_payload(version, sha256_hex))
            return True
        except Exception:
            return False

    @staticmethod
    def sha256_of_file(path) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()


def compare_versions(a: str, b: str) -> int:
    """So sánh 2 chuỗi phiên bản. Trả -1 / 0 / 1 (a < b / a == b / a > b).
    Mỗi phần tách theo "." được parse thành số nguyên; phần không parse
    được coi như 0; thiếu phần coi như 0 (vd "1.1" == "1.1.0")."""
    def _parts(version):
        out = []
        for piece in str(version or "").strip().split("."):
            try:
                out.append(int(piece))
            except ValueError:
                out.append(0)
        return out or [0]

    pa, pb = _parts(a), _parts(b)
    for x, y in zip(pa, pb):
        if x != y:
            return -1 if x < y else 1
    if len(pa) != len(pb):
        rest_a = pa[len(pb):] if len(pa) > len(pb) else []
        rest_b = pb[len(pa):] if len(pb) > len(pa) else []
        if any(v != 0 for v in rest_a):
            return 1
        if any(v != 0 for v in rest_b):
            return -1
    return 0


class PackageStore:
    """Kho gói client: metadata trong JsonStore + file zip trong thư mục
    `packages_dir` (mặc định `<data_dir>/packages`)."""

    def __init__(self, store, packages_dir):
        self.store = store
        self.packages_dir = Path(packages_dir)

    def _pkgs(self):
        return self.store.data.setdefault("packages", {})

    def list(self):
        """Danh sách gói, xếp theo phiên bản tăng dần."""
        records = list(self._pkgs().values())
        records.sort(key=lambda r: [int(p) if p.isdigit() else 0
                                    for p in str(r.get("version", "")).split(".")])
        return records

    def get(self, version: str):
        if not version:
            return None
        return self._pkgs().get(str(version))

    def add(self, record: dict):
        """Thêm/cập nhật metadata 1 gói. Nếu bản cũ cùng version có tên
        file khác thì xóa file cũ. Trả bản ghi đã lưu."""
        version = str(record["version"])
        old = self._pkgs().get(version)
        if old and old.get("filename") != record.get("filename"):
            try:
                os.remove(self.packages_dir / str(old["filename"]))
            except OSError:
                pass
        self._pkgs()[version] = dict(record)
        self.store.save()
        return self._pkgs()[version]

    def delete(self, version: str) -> bool:
        """Xóa metadata + file zip của 1 gói. Trả False nếu không có gói."""
        rec = self._pkgs().pop(str(version), None)
        if rec is None:
            return False
        try:
            os.remove(self.packages_dir / str(rec.get("filename", "")))
        except OSError:
            pass
        self.store.save()
        return True

    def file_path(self, version: str):
        """Đường dẫn file zip của gói, hoặc None nếu không có gói."""
        rec = self.get(version)
        if not rec:
            return None
        return self.packages_dir / str(rec.get("filename", ""))

    def latest(self):
        """Gói có phiên bản cao nhất, hoặc None nếu kho trống."""
        records = self.list()
        return records[-1] if records else None

    def latest_newer_than(self, version: str):
        """Gói mới nhất mà phiên bản của nó lớn hơn `version`
        (dùng để báo client có bản nâng cấp). None nếu không có."""
        newer = [r for r in self.list()
                 if compare_versions(str(r.get("version", "")), version) > 0]
        return newer[-1] if newer else None
