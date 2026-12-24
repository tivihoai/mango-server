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
import re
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
            if os.name != "nt":
                try:
                    if self.key_path.stat().st_mode & 0o077:
                        os.chmod(self.key_path, 0o600)
                except OSError:
                    pass
            data = self.key_path.read_bytes()
            self._private_key = serialization.load_pem_private_key(data, password=None)
        else:
            self._private_key = ed25519.Ed25519PrivateKey.generate()
            self.key_path.parent.mkdir(parents=True, exist_ok=True)
            pem = self._private_key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption())
            if os.name != "nt":
                # Tao thang 0600 (O_EXCL): khong co cua so khoa rieng
                # doc duoc boi user khac giua write va chmod.
                fd = os.open(self.key_path,
                             os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    os.write(fd, pem)
                finally:
                    os.close(fd)
            else:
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


def _version_parts(version):
    """Các thành phần số của phiên bản: "2.3.1-linux" -> [2, 3, 1]
    (1.4.1: phần "1-linux" lấy số đầu 1, không phải 0)."""
    out = []
    for piece in str(version or "").strip().split("."):
        digits = ""
        for ch in piece.strip():
            if ch.isdigit():
                digits += ch
            else:
                break
        out.append(int(digits) if digits else 0)
    return out or [0]


def compare_versions(a: str, b: str) -> int:
    """So sánh 2 chuỗi phiên bản. Trả -1 / 0 / 1 (a < b / a == b / a > b).
    Mỗi phần tách theo "." được parse thành số nguyên; phần không parse
    được coi như 0; thiếu phần coi như 0 (vd "1.1" == "1.1.0")."""
    pa, pb = _version_parts(a), _version_parts(b)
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


# ----- Platform guard nâng cấp (1.4.2) -----
# Sự cố PCA: dashboard nâng cấp với target trống gọi latest() trên MỌI
# nền tảng; 2.3.0 / 2.3.0-macos / 2.3.0-linux bằng số nên gói chèn sau
# (Linux) thắng và bị đẩy xuống máy Windows integrated -> crash loop.
# Từ 1.4.2 mọi đường đặt target (dashboard, MCP, heartbeat ack) đều
# kiểm tra nền tảng gói khớp nền tảng máy, và máy integrated stack
# (engine 0.15.x, PC1/PCA) không nhận gói client zip qua đường này.

PLATFORMS = ("windows", "macos", "linux", "android", "engine")

_PLATFORM_ALIASES = {
    "windows": "windows", "win": "windows", "win32": "windows",
    "win64": "windows", "microsoft windows": "windows",
    "macos": "macos", "mac": "macos", "darwin": "macos",
    "osx": "macos", "os x": "macos", "mac os": "macos",
    "linux": "linux", "ubuntu": "linux", "debian": "linux",
    "android": "android",
    "engine": "engine",
}


def normalize_platform(value):
    """Chuẩn hóa tên nền tảng tự do -> windows/macos/linux/android/
    engine, hoặc None nếu không nhận ra."""
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    if text in _PLATFORM_ALIASES:
        return _PLATFORM_ALIASES[text]
    for alias, platform in _PLATFORM_ALIASES.items():
        if alias in text:
            return platform
    return None


def _explicit_platform(text: str):
    """Nền tảng ghi rõ trong chuỗi (version/tên file), None nếu không
    có dấu hiệu nào. Thứ tự quan trọng: engine/android trước desktop."""
    t = str(text or "").lower()
    if not t:
        return None
    # Gói deploy engine (MangoMCP 0.14/0.15, vd "0.15.0-pca3",
    # "0.15.0-admin1", tên file chứa "engine") không phải gói client.
    if ("engine" in t
            or re.search(r"0\.(?:14|15)\.\d+[-_]", t)
            or re.search(r"[-_]admin\d*\b", t)
            or ("mangomcp" in t and "client" not in t)):
        return "engine"
    if ".apk" in t or "android" in t:
        return "android"
    if "linux" in t:
        return "linux"
    if ("macos" in t or "darwin" in t or "osx" in t
            or re.search(r"[-_]mac(?:[-_.]|$)", t)):
        return "macos"
    if ("windows" in t or t.endswith((".exe", ".msi"))
            or re.search(r"[-_]win(?:32|64)?(?:[-_.]|$)", t)):
        return "windows"
    return None


def package_platform(version=None, filename=None) -> str:
    """Nền tảng của 1 gói nâng cấp, suy từ version và/hoặc tên file.

    Nhận cả bản ghi gói (dict có version/filename) ở tham số đầu.
    "-linux" -> linux, "-macos"/"macos" -> macos, ".apk"/"android" ->
    android, gói deploy engine ("0.15.0-pca3", "admin1", "engine") ->
    engine, semver trơn ("2.3.0") -> windows (quy ước kho gói từ đầu:
    bản Windows không mang hậu tố). Không có thông tin -> "unknown"."""
    if isinstance(version, dict):
        filename = filename or version.get("filename")
        version = version.get("version")
    explicit = _explicit_platform(f"{version or ''} {filename or ''}")
    if explicit:
        return explicit
    if re.search(r"\d", f"{version or ''} {filename or ''}"):
        return "windows"
    return "unknown"


# Tool chỉ bản Windows mới có (đối chiếu DEFAULT_ALLOWED_TOOLS của
# client / client-mac / client-linux: tập tool lồng nhau
# linux < macos < windows, mac hơn linux ở desktop_*/registry_*).
_WINDOWS_ONLY_TOOLS = {
    "powershell", "auto_logon_enable", "auto_logon_disable",
    "user_add", "user_remove", "user_set_default", "switch_user",
    "click_label", "multi_click", "click_control", "get_control_text",
    "set_control_text", "set_busy_overlay", "tunnel_info",
}


def _engine_version(rec) -> str:
    """Bản engine (MangoMCP local) máy báo qua heartbeat: field
    `version` của registry (client_version là bản client 2.x)."""
    if not isinstance(rec, dict):
        return ""
    for field in ("engine_version", "mcp_version", "mango_version",
                  "version"):
        value = str(rec.get(field) or "").strip()
        if value:
            return value
    stats = rec.get("stats")
    if isinstance(stats, dict):
        return str(stats.get("version") or "").strip()
    return ""


def is_integrated_stack(rec) -> bool:
    """Máy integrated stack (PC1/PCA): engine 0.15.x chạy tích hợp
    cùng client. Đẩy gói client zip xuống các máy này qua dashboard/
    MCP từng gây crash loop (PCA) nên bị chặn hẳn; chỉ hủy target
    (cancel) được phép. Nâng cấp các máy này đi đường deploy riêng."""
    return bool(re.match(r"0\.15(?:\.|$)", _engine_version(rec)))


def machine_platform(rec) -> str:
    """Nền tảng của 1 máy từ bản ghi registry.

    Ưu tiên field tường minh (platform/os/operating_system..., kể cả
    trong stats), rồi hậu tố client_version, rồi suy từ reported_tools
    + tên máy: tool android -> android; tool chỉ-Windows (powershell
    ...) hoặc engine 0.14/0.15 -> windows; tên .local/MacBook hoặc có
    desktop_click+registry_get (mac có, linux không) -> macos; có
    tool mà thiếu cả desktop_click lẫn registry_get -> linux.
    Không có dấu hiệu nào -> "windows" (mặc định đội máy + quy ước
    semver trơn = Windows; máy mac/linux thật luôn có dấu hiệu trên,
    và mặc định này chỉ cho phép gói Windows nên không lặp lại sự cố
    đẩy gói Linux xuống máy chưa rõ nền tảng)."""
    if not isinstance(rec, dict):
        return "windows"
    for field in ("platform", "os", "operating_system", "os_name",
                  "system"):
        platform = normalize_platform(rec.get(field))
        if platform:
            return platform
    stats = rec.get("stats")
    if isinstance(stats, dict):
        for field in ("platform", "os", "operating_system", "os_name",
                      "system"):
            platform = normalize_platform(stats.get(field))
            if platform:
                return platform
    # Hậu tố nền tảng trong bản client máy đang chạy, nếu có
    # (vd "2.3.0-linux"); semver trơn không phải bằng chứng.
    explicit = _explicit_platform(str(rec.get("client_version") or ""))
    if explicit and explicit != "engine":
        return explicit
    tools = {str(t) for t in (rec.get("reported_tools") or [])}
    name = str(rec.get("name") or "").lower()
    if any("android" in t for t in tools) or "android" in name:
        return "android"
    # Ten may la bang chung manh hon reported_tools: may mac/linux
    # duyet Full co the bao lai toan bo scope 113 tool (ke ca
    # powershell) du khong chay duoc tool do.
    if (name.endswith(".local") or "macbook" in name or "imac" in name
            or "mac-mini" in name or "macmini" in name):
        return "macos"
    if tools & _WINDOWS_ONLY_TOOLS:
        return "windows"
    if re.match(r"0\.(?:14|15)(?:\.|$)", _engine_version(rec)):
        return "windows"
    if "desktop_click" in tools and "registry_get" in tools:
        return "macos"
    if tools and "desktop_click" not in tools \
            and "registry_get" not in tools:
        return "linux"
    return "windows"


def upgrade_block_reason(rec, pkg_or_version, filename=None):
    """Lý do chặn 1 gói nâng cấp cho 1 máy, hoặc None nếu được phép.

    Trả (error_code, message): INTEGRATED_STACK cho máy engine
    0.15.x (mọi gói client zip), PLATFORM_MISMATCH khi nền tảng gói
    khác nền tảng máy (kể cả gói engine/android đẩy xuống desktop)."""
    if isinstance(pkg_or_version, dict):
        version = str(pkg_or_version.get("version") or "")
        pkg_platform = package_platform(pkg_or_version)
    else:
        version = str(pkg_or_version or "")
        pkg_platform = package_platform(version, filename)
    if is_integrated_stack(rec):
        return ("INTEGRATED_STACK",
                f"May dung integrated stack (engine "
                f"{_engine_version(rec)}, PC1/PCA): khong nang cap "
                f"client zip qua dashboard/MCP, dung quy trinh deploy "
                f"rieng. Chi huy target (cancel) duoc phep.")
    platform = machine_platform(rec)
    if pkg_platform != platform:
        return ("PLATFORM_MISMATCH",
                f"Goi {version or '(khong ro)'} la ban {pkg_platform}, "
                f"may la {platform}: tu choi dat target de tranh "
                f"crash loop nang cap sai nen tang.")
    return None


class PackageStore:
    """Kho gói client: metadata trong JsonStore + file zip trong thư mục
    `packages_dir` (mặc định `<data_dir>/packages`)."""

    def __init__(self, store, packages_dir):
        self.store = store
        self.packages_dir = Path(packages_dir)

    def _pkgs(self):
        return self.store.data.setdefault("packages", {})

    def list(self):
        """Danh sách gói, xếp theo phiên bản tăng dần (phần số, hậu tố
        nền tảng không làm mất số patch: 2.3.1-linux > 2.3.0)."""
        records = list(self._pkgs().values())
        records.sort(key=lambda r: (_version_parts(r.get("version", "")),
                                    str(r.get("version", ""))))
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

    def latest(self, platform: str = None):
        """Gói có phiên bản cao nhất, hoặc None nếu kho trống.

        Có `platform` thì chỉ xét gói đúng nền tảng đó (1.4.2: đường
        nâng cấp luôn truyền nền tảng máy; không truyền chỉ còn dùng
        cho hiển thị/thống kê, KHÔNG dùng để đặt target — latest()
        không lọc từng chọn gói Linux cho máy Windows khi các bản
        bằng số nhau)."""
        if platform:
            return self.latest_for_platform(platform)
        records = self.list()
        return records[-1] if records else None

    def latest_for_platform(self, platform: str):
        """Gói mới nhất (số phiên bản cao nhất) đúng `platform`, hoặc
        None nếu kho không có gói nào của nền tảng đó. Gói engine/
        android không bao giờ lọt vào lựa chọn cho desktop vì lọc
        khớp nền tảng tuyệt đối."""
        platform = normalize_platform(platform) or platform
        records = [r for r in self.list()
                   if package_platform(r) == platform]
        return records[-1] if records else None

    def latest_newer_than(self, version: str, platform: str = None):
        """Gói mới nhất mà phiên bản của nó lớn hơn `version`
        (dùng để báo client có bản nâng cấp). None nếu không có.
        Có `platform` thì chỉ xét gói đúng nền tảng đó."""
        newer = [r for r in self.list()
                 if compare_versions(str(r.get("version", "")), version) > 0
                 and (not platform or package_platform(r) == platform)]
        return newer[-1] if newer else None
