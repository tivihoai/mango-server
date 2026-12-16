"""Xác thực của Mango Server 1.0.

4 loại credential (theo thiết kế §5). Mọi thứ chỉ lưu dạng hash SHA-256
trong auth.json; giá trị thô chỉ xuất hiện đúng 1 lần lúc tạo rồi đưa cho
người giữ, Server không lưu lại:

(a) Mật khẩu quản trị Server — Quản trị viên đặt, chỉ lưu hash scrypt
    có salt (từ 1.2.2; hash SHA-256 cũ vẫn đăng nhập được 1 lần rồi tự
    nâng cấp lên scrypt). Dùng đăng nhập dashboard và làm mọi việc quản trị.
(b) Mã đăng ký (enrollment token) — dùng 1 lần, hạn ~24h, lưu hash.
    Máy mới dùng mã này đổi lấy credential máy bền vững; mã vô hiệu ngay
    sau khi dùng.
(c) Credential máy (machine_id + secret) — secret chỉ lưu hash trong
    registry.json; thu hồi/xoay được.
(d) Token Agent — mỗi Agent 1 token, gắn phạm vi (máy nào + nhóm tool
    nào), lưu hash, thu hồi được. Token của Quản trị viên = toàn quyền mọi máy.

Không có hàm nào ở đây trả về secret/token thô đã lưu (vì không lưu).
"""
import time

from .security import (hash_matches, hash_password, new_machine_id,
                       new_token, sha256, verify_password)

ENROLLMENT_TTL_SECONDS = 24 * 3600  # mã đăng ký hết hạn sau 24 giờ (mặc định)
ENROLLMENT_TTL_MIN_SECONDS = 60          # 1 phút
ENROLLMENT_TTL_MAX_SECONDS = 30 * 24 * 3600  # 30 ngày
MACHINE_SECRET_TTL_SECONDS = 0      # 0 = credential máy không hết hạn
ADMIN_PASSWORD_MIN_LENGTH = 12     # 1.2.2: mật khẩu quản trị tối thiểu 12 ký tự
MAX_PENDING_MACHINES_DEFAULT = 20   # 1.2.2: tối đa máy pending cùng lúc
MAX_PENDING_MACHINES_MIN = 1
MAX_PENDING_MACHINES_MAX = 1000


def _now() -> int:
    return int(time.time())


class AuthStore:
    """Quản lý mật khẩu quản trị + mã đăng ký + token Agent.

    `store` là JsonStore trỏ tới auth.json với cấu trúc:
      {"admin_password_sha256": str,  # 1.2.2: thực ra là hash scrypt
                                       # ("scrypt$..."); SHA-256 cũ vẫn đọc được
       "enrollment_tokens": [ {"token_sha256", "created_at", "expires_at",
                               "used": bool, "used_by": str|None, "label": str} ],
       "agent_tokens": [ {"id", "name", "token_sha256", "machines": [...],
                          "tool_groups": [...], "enabled": bool,
                          "created_at": int, "last_used_at": int} ]}
    """

    def __init__(self, store):
        self.store = store

    # ----- (a) Mật khẩu quản trị -----
    def admin_password_set(self) -> bool:
        # 1.2.2: mật khẩu lưu bằng scrypt ("scrypt$...") hoặc SHA-256 cũ
        # (64 ký tự hex, sẽ tự nâng cấp khi đăng nhập thành công).
        return bool(str(self.store.data.get("admin_password_sha256", "")).strip())

    def set_admin_password(self, password: str):
        """Đặt mật khẩu quản trị mới (tối thiểu 12 ký tự, lưu scrypt+salt).

        Ghi đè cả hash SHA-256 cũ nếu có (đổi mật khẩu = nâng cấp hash).
        """
        if not password or len(password) < ADMIN_PASSWORD_MIN_LENGTH:
            raise ValueError(
                f"Mat khau quan tri phai co it nhat {ADMIN_PASSWORD_MIN_LENGTH} ky tu")
        self.store.data["admin_password_sha256"] = hash_password(password)
        self.store.save()

    def verify_admin_password(self, password: str) -> bool:
        stored = str(self.store.data.get("admin_password_sha256", ""))
        ok, needs_rehash = verify_password(password or "", stored)
        if ok and needs_rehash:
            # Mật khẩu cũ (SHA-256) đăng nhập được 1 lần rồi tự nâng cấp
            # lên scrypt ngay — không bắt Quản trị viên đổi tay.
            self.store.data["admin_password_sha256"] = hash_password(password)
            self.store.save()
        return ok

    # ----- Giới hạn máy pending (1.2.2) -----
    def get_max_pending_machines(self) -> int:
        """Số máy pending tối đa cùng lúc (mặc định 20)."""
        try:
            value = int(self.store.data.get("settings", {}).get(
                "max_pending_machines", MAX_PENDING_MACHINES_DEFAULT))
        except (TypeError, ValueError):
            return MAX_PENDING_MACHINES_DEFAULT
        if MAX_PENDING_MACHINES_MIN <= value <= MAX_PENDING_MACHINES_MAX:
            return value
        return MAX_PENDING_MACHINES_DEFAULT

    def set_max_pending_machines(self, count: int):
        """Đổi giới hạn máy pending (1..1000)."""
        count = int(count)
        if not MAX_PENDING_MACHINES_MIN <= count <= MAX_PENDING_MACHINES_MAX:
            raise ValueError(
                "Gioi han may pending phai tu 1 den 1000")
        self.store.data.setdefault("settings", {})["max_pending_machines"] = count
        self.store.save()

    # ----- (b) Mã đăng ký -----
    def get_enrollment_ttl(self) -> int:
        """Hạn mã đăng ký (giây) từ settings trong auth.json.
        Mặc định ENROLLMENT_TTL_SECONDS; giá trị ngoài khoảng cho phép
        thì rơi về mặc định (fail-safe)."""
        try:
            value = int(self.store.data.get("settings", {}).get(
                "enrollment_ttl_seconds", ENROLLMENT_TTL_SECONDS))
        except (TypeError, ValueError):
            return ENROLLMENT_TTL_SECONDS
        if ENROLLMENT_TTL_MIN_SECONDS <= value <= ENROLLMENT_TTL_MAX_SECONDS:
            return value
        return ENROLLMENT_TTL_SECONDS

    def set_enrollment_ttl(self, seconds: int):
        """Đổi hạn mã đăng ký. `seconds` phải là số nguyên
        60..2592000 (1 phút..30 ngày), ngược lại raise ValueError."""
        seconds = int(seconds)
        if not ENROLLMENT_TTL_MIN_SECONDS <= seconds <= ENROLLMENT_TTL_MAX_SECONDS:
            raise ValueError(
                "Han ma dang ky phai tu 60 den 2592000 giay (1 phut..30 ngay)")
        self.store.data.setdefault("settings", {})["enrollment_ttl_seconds"] = seconds
        self.store.save()

    def create_enrollment_token(self, label: str = "") -> str:
        """Tạo mã đăng ký mới, trả về mã thô (chỉ hiện 1 lần này)."""
        token = new_token(24)
        rec = {
            "token_sha256": sha256(token),
            "label": label or "",
            "created_at": _now(),
            "expires_at": _now() + self.get_enrollment_ttl(),
            "used": False,
            "used_by": None,
        }
        self.store.data.setdefault("enrollment_tokens", []).append(rec)
        self.store.save()
        return token

    def list_enrollment_tokens(self):
        out = []
        for rec in self.store.data.get("enrollment_tokens", []):
            out.append({
                "label": rec.get("label", ""),
                "created_at": rec.get("created_at", 0),
                "expires_at": rec.get("expires_at", 0),
                "used": bool(rec.get("used", False)),
                "used_by": rec.get("used_by"),
                "expired": _now() > int(rec.get("expires_at", 0)),
            })
        return out

    def revoke_enrollment_token(self, token_sha256: str) -> bool:
        for rec in self.store.data.get("enrollment_tokens", []):
            if rec.get("token_sha256") == token_sha256:
                rec["used"] = True
                rec["used_by"] = rec.get("used_by") or "revoked"
                self.store.save()
                return True
        return False

    def consume_enrollment_token(self, token: str):
        """Kiểm tra + vô hiệu mã đăng ký. Trả bản ghi nếu hợp lệ, None nếu
        không hợp lệ / hết hạn / đã dùng. Mã chỉ dùng được 1 lần."""
        if not token:
            return None
        digest = sha256(token)
        for rec in self.store.data.get("enrollment_tokens", []):
            if rec.get("token_sha256") == digest:
                if rec.get("used"):
                    return None
                if _now() > int(rec.get("expires_at", 0)):
                    return None
                rec["used"] = True
                self.store.save()
                return rec
        return None

    # ----- (d) Token Agent -----
    def create_agent_token(self, name: str, machines, tool_groups):
        """Tạo token Agent mới. `machines`: ["*"] (mọi máy) hoặc danh sách
        machine_id. `tool_groups`: subset của {"read","control","files",
        "admin"}. Trả (bản ghi công khai, token thô chỉ hiện 1 lần)."""
        token = "mango_agent_" + new_token(24)
        rec = {
            "id": "agent_" + new_token(6).replace("-", "").replace("_", "")[:12],
            "name": name or "agent",
            "token_sha256": sha256(token),
            "machines": list(machines or []),
            "tool_groups": list(tool_groups or []),
            "enabled": True,
            "created_at": _now(),
            "last_used_at": 0,
        }
        self.store.data.setdefault("agent_tokens", []).append(rec)
        self.store.save()
        return rec, token

    def list_agent_tokens(self):
        out = []
        for rec in self.store.data.get("agent_tokens", []):
            out.append({
                "id": rec.get("id"),
                "name": rec.get("name"),
                "machines": list(rec.get("machines", [])),
                "tool_groups": list(rec.get("tool_groups", [])),
                "enabled": bool(rec.get("enabled", True)),
                "created_at": rec.get("created_at", 0),
                "last_used_at": rec.get("last_used_at", 0),
            })
        return out

    def verify_agent_token(self, token: str):
        """Trả bản ghi token nếu hợp lệ + đang bật, ngược lại None.
        Cập nhật last_used_at tối đa 1 lần/phút."""
        if not token:
            return None
        digest = sha256(token)
        for rec in self.store.data.get("agent_tokens", []):
            if rec.get("token_sha256") == digest and rec.get("enabled", True):
                now = _now()
                if now - int(rec.get("last_used_at", 0)) > 60:
                    rec["last_used_at"] = now
                    self.store.save()
                return rec
        return None

    def update_agent_token(self, token_id: str, name=None, machines=None,
                           tool_groups=None):
        """Sua ten/may/nhom tool cua token Agent (1.3.1). Giu nguyen
        token_sha256, enabled, created_at, last_used_at. Quyen moi co
        hieu luc ngay vi verify_agent_token doc ban ghi truc tiep.
        Tra ban ghi cong khai, None neu khong ton tai, ValueError neu
        gia tri khong hop le."""
        for rec in self.store.data.get("agent_tokens", []):
            if rec.get("id") != token_id:
                continue
            # Kiem tra toan bo truoc khi ghi.
            new_name = rec.get("name")
            if name is not None:
                new_name = str(name).strip()
                if not new_name:
                    raise ValueError("Ten token khong duoc de trong")
            new_machines = (_validate_machines(machines)
                            if machines is not None
                            else list(rec.get("machines") or []))
            new_groups = (_validate_tool_groups(tool_groups)
                          if tool_groups is not None
                          else list(rec.get("tool_groups") or []))
            rec["name"] = new_name
            rec["machines"] = new_machines
            rec["tool_groups"] = new_groups
            self.store.save()
            return [t for t in self.list_agent_tokens()
                    if t["id"] == token_id][0]
        return None

    def set_agent_token_enabled(self, token_id: str, enabled: bool) -> bool:
        for rec in self.store.data.get("agent_tokens", []):
            if rec.get("id") == token_id:
                rec["enabled"] = bool(enabled)
                self.store.save()
                return True
        return False

    def delete_agent_token(self, token_id: str) -> bool:
        before = len(self.store.data.get("agent_tokens", []))
        self.store.data["agent_tokens"] = [
            r for r in self.store.data.get("agent_tokens", [])
            if r.get("id") != token_id
        ]
        if len(self.store.data.get("agent_tokens", [])) != before:
            self.store.save()
            return True
        return False

TOOL_GROUPS = ("read", "control", "files", "admin")


def _validate_machines(machines):
    if not isinstance(machines, (list, tuple)):
        raise ValueError("machines phai la danh sach")
    out = []
    for m in machines:
        m = str(m).strip()
        if m and m not in out:
            out.append(m)
    if not out:
        raise ValueError("Phai chon it nhat 1 may (hoac *)")
    return ["*"] if "*" in out else out


def _validate_tool_groups(tool_groups):
    if isinstance(tool_groups, str):
        parts = tool_groups.replace(",", " ").split()
    elif isinstance(tool_groups, (list, tuple)):
        parts = [str(g) for g in tool_groups]
    else:
        raise ValueError("tool_groups phai la danh sach")
    out = []
    for g in parts:
        g = g.strip().lower()
        if g.startswith("mcp:"):
            g = g[4:]
        if g not in TOOL_GROUPS:
            raise ValueError("Nhom tool khong hop le: " + g)
        if g not in out:
            out.append(g)
    if not out:
        raise ValueError("Phai chon it nhat 1 nhom tool")
    return sorted(out, key=lambda g: TOOL_GROUPS.index(g))


def make_machine_credential():
    """Sinh credential máy bền vững: (machine_id, secret thô).
    Secret chỉ hiện 1 lần này; Server chỉ lưu hash của nó."""
    return new_machine_id(), new_token(32)
