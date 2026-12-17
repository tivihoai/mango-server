"""Registry máy của Mango Server 1.0.

Mỗi máy 1 bản ghi trong registry.json:
  {"machine_id", "name", "reg_no", "version", "status", "secret_sha256",
   "created_at", "last_heartbeat", "last_ip", "agent_connected",
   "approved_by", "approved_at"}

"reg_no" là số thứ tự đăng ký, ổn định vĩnh viễn (port từ live 1.2.3):
gán lúc enroll theo thứ tự đăng ký (1, 2, 3...), không bao giờ tái dùng
số của máy đã xóa, đổi tên máy không đổi số. Dashboard hiện số này ở
cột # để gọi máy theo số (vd "máy 7" = PC1).

Trạng thái (status):
- "pending"  : mới enroll, CHỜ SẾP DUYỆT (mặc định theo thiết kế).
- "approved" : Quản trị viên đã duyệt, được điều khiển qua machine_call.
  Lúc duyệt (1.3.3) Server gán desired_scope theo scope_profile:
  mặc định "full" (toàn bộ tool), admin chọn "restricted" thì scope
  thu hẹp 62 tool cũ. Pending không gọi được tool nào.
- "rejected" : Quản trị viên từ chối (máy lạ). Không được điều khiển.
- "revoked"  : đã thu hồi credential. Máy đó nối lại sẽ bị từ chối.

Online/offline: máy gửi heartbeat ~30s; quá 90s không thấy heartbeat thì
coi là offline. Trạng thái online chỉ là suy ra từ last_heartbeat, không
lưu riêng.
"""
import time

from .security import hash_matches, sha256
from .toolgroups import (ALL_TOOLS, DEFAULT_SCOPE_PROFILE,
                         RESTRICTED_SCOPE, scope_for_profile)

HEARTBEAT_TIMEOUT_SECONDS = 90  # quá 90s không heartbeat => offline
# Secret cũ vẫn dùng được trong 24h sau khi xoay, để máy đang chạy
# kịp lấy secret mới (1.2.2). Hết grace thì secret cũ chết hẳn.
ROTATED_SECRET_GRACE_SECONDS = 24 * 3600


def _now() -> int:
    return int(time.time())


class Registry:
    def __init__(self, store):
        self.store = store

    def _machines(self):
        return self.store.data.setdefault("machines", {})

    def _next_reg_no(self) -> int:
        """Số thứ tự đăng ký tiếp theo: max reg_no hiện có + 1.
        Không tái dùng số của máy đã xóa — số này ổn định vĩnh viễn.
        Dùng mốc cao nhất đã cấp (reg_no_seq, lưu bền trong store) để
        số không bị tái dùng khi máy mang số lớn nhất bị xóa. Mốc này
        được ghi đĩa cùng lần save() của hàm gọi (enroll/ensure_reg_nos)."""
        try:
            best = int(self.store.data.get("reg_no_seq") or 0)
        except (TypeError, ValueError):
            best = 0
        for rec in self._machines().values():
            try:
                n = int(rec.get("reg_no") or 0)
            except (TypeError, ValueError):
                n = 0
            if n > best:
                best = n
        nxt = best + 1
        self.store.data["reg_no_seq"] = nxt
        return nxt

    def ensure_reg_nos(self) -> int:
        """Gán số thứ tự đăng ký cho các máy cũ chưa có reg_no.

        Xếp theo (created_at, machine_id) — đúng thứ tự đăng ký ban đầu —
        tiếp nối từ số lớn nhất đã có. Chỉ lưu file khi có thay đổi.
        Trả số máy vừa được gán."""
        def _valid(n):
            return isinstance(n, int) and not isinstance(n, bool) and n > 0

        missing = [rec for rec in self._machines().values()
                   if not _valid(rec.get("reg_no"))]
        if not missing:
            return 0
        nxt = self._next_reg_no()
        for rec in sorted(
                missing,
                key=lambda r: (int(r.get("created_at") or 0),
                               str(r.get("machine_id") or ""))):
            rec["reg_no"] = nxt
            nxt += 1
        self.store.save()
        return len(missing)

    def enroll(self, name: str, version: str, secret: str, machine_id: str,
               last_ip: str = ""):
        """Ghi máy mới vào registry ở trạng thái pending. Trả bản ghi.

        `last_ip` là IP máy lúc enroll (1.3.2, enroll không cần mã):
        dashboard hiện IP này cạnh máy pending để quản trị viên đối
        chiếu trước khi duyệt, kể cả khi máy chưa gửi heartbeat."""
        now = _now()
        rec = {
            "machine_id": machine_id,
            "name": (name or machine_id).strip() or machine_id,
            "reg_no": self._next_reg_no(),
            "version": version or "",
            "status": "pending",
            "secret_sha256": sha256(secret),
            "created_at": now,
            "last_heartbeat": 0,
            "last_ip": str(last_ip or ""),
            "agent_connected": False,
            "approved_by": None,
            "approved_at": 0,
            # Field 1.1 (Nấc 2): client báo qua heartbeat, Server lưu.
            "client_version": "",
            "reported_tools": [],
            "desired_scope": None,
            # Field 1.3.3: profile scope gán lúc duyệt ("full" mặc
            # định / "restricted"; "custom" khi admin đặt scope tay;
            # None = chưa duyệt, chưa có quyền gọi tool nào).
            "scope_profile": None,
            "target_version": None,
            "upgrade_status": "",
            "upgrade_status_at": 0,
            "last_seen_scope_at": 0,
            # Field 1.2.2: xoay secret (R3). secret_created_at dùng để
            # client tự xoay định kỳ (90 ngày); previous_* giữ secret cũ
            # trong grace 24h để máy kịp lấy secret mới; rotation_required
            # = admin vừa bấm xoay trên dashboard, máy phải tự xoay khi nối lại.
            "credential_created_at": now,
            "credential_rotated_at": 0,
            "previous_secret_sha256": "",
            "previous_secret_expires_at": 0,
            "rotation_required": False,
        }
        self._machines()[machine_id] = rec
        self.store.save()
        return rec

    def get(self, machine_id: str):
        return self._machines().get(machine_id)

    def verify_machine(self, machine_id: str, secret: str):
        """Kiểm tra credential máy. Trả bản ghi nếu đúng secret và chưa bị
        thu hồi; ngược lại None. Máy pending/rejected vẫn xác thực được
        (để gửi heartbeat và hiện trong dashboard) nhưng không được gọi
        machine_call cho tới khi approved. So sánh bằng compare_digest
        (chống timing attack, 1.2.2). Chỉ chấp nhận secret hiện tại;
        muốn cả secret cũ trong grace thì dùng verify_machine_grace."""
        rec = self._machines().get(machine_id)
        if not rec or not secret:
            return None
        if rec.get("status") == "revoked":
            return None
        if not hash_matches(secret, str(rec.get("secret_sha256", ""))):
            return None
        return rec

    def verify_machine_grace(self, machine_id: str, secret: str):
        """Như verify_machine, nhưng chấp nhận cả secret cũ trong 24h
        sau khi xoay (để máy kịp lấy secret mới). Trả (bản ghi,
        via_previous: bool) hoặc (None, False)."""
        rec = self._machines().get(machine_id)
        if not rec or not secret:
            return None, False
        if rec.get("status") == "revoked":
            return None, False
        if hash_matches(secret, str(rec.get("secret_sha256", ""))):
            return rec, False
        prev = str(rec.get("previous_secret_sha256", ""))
        if (prev and _now() <= int(rec.get("previous_secret_expires_at", 0))
                and hash_matches(secret, prev)):
            return rec, True
        return None, False

    def update_reported(self, machine_id: str, client_version=None,
                        allowed_tools=None):
        """Lưu thông tin client báo qua heartbeat (Nấc 2, §2.2).
        `client_version`/`allowed_tools` là None khi client 1.0 không gửi
        (giữ nguyên giá trị cũ). Trả bản ghi hoặc None."""
        rec = self._machines().get(machine_id)
        if not rec:
            return None
        changed = False
        if client_version is not None:
            rec["client_version"] = str(client_version or "")
            changed = True
        if allowed_tools is not None:
            if not isinstance(allowed_tools, list):
                allowed_tools = []
            rec["reported_tools"] = [str(t) for t in allowed_tools]
            rec["last_seen_scope_at"] = _now()
            changed = True
        if changed:
            self.store.save()
        return rec

    def sync_name(self, machine_id: str, hostname) -> bool:
        """Đồng bộ tên máy theo hostname thực tế (dashboard 1.2.x).

        Monitor gọi sau mỗi lượt lấy system_info: tên Windows đổi thì
        dashboard hiện tên mới ngay lượt quét sau, không cần enroll lại.
        Chỉ cập nhật khi hostname là chuỗi không rỗng và khác tên hiện
        tại. Không đổi machine_id hay trường nào khác. Trả True nếu đã
        đổi tên, False nếu không đổi/không tìm thấy máy."""
        if not isinstance(hostname, str):
            return False
        hostname = hostname.strip()
        if not hostname:
            return False
        rec = self._machines().get(machine_id)
        if not rec:
            return False
        if rec.get("name") == hostname:
            return False
        rec["name"] = hostname
        self.store.save()
        return True

    def set_desired_scope(self, machine_id: str, scope) -> bool:
        """Đặt scope Quản trị viên muốn cho máy (Nấc 2, §2.3). `scope` phải là
        list[str], mỗi phần tử là tên tool không rỗng; scope rỗng [] =
        cấm hết (cho phép, Quản trị viên tự chịu). Sai định dạng -> ValueError.
        Trả False nếu không tìm thấy máy."""
        if (not isinstance(scope, list)
                or any(not isinstance(t, str) or not t.strip() for t in scope)):
            raise ValueError("desired_scope phai la danh sach ten tool (chuoi khong rong)")
        rec = self._machines().get(machine_id)
        if not rec:
            return False
        rec["desired_scope"] = [t.strip() for t in scope]
        # Đặt scope tay (1.3.3): không còn đúng profile nào nữa.
        rec["scope_profile"] = "custom"
        self.store.save()
        return True

    def refresh_profile_scopes(self) -> int:
        """1.4.0: máy đã duyệt theo profile full/restricted nhận scope
        profile hiện tại (thêm tool Assist mới khi nâng cấp Server).
        Máy scope custom không đụng. Trả số máy đã cập nhật."""
        changed = 0
        for rec in self._machines().values():
            if rec.get("status") != "approved":
                continue
            profile = rec.get("scope_profile")
            if profile not in ("full", "restricted"):
                continue
            scope = scope_for_profile(profile)
            current = list(rec.get("desired_scope") or [])
            # Chi nang cap khi scope hien tai dung profile CU (truoc
            # 1.4.0); scope tay/restore khac profile thi giu nguyen.
            assist = {x for x in ALL_TOOLS if x.startswith("assist_")
                      or x in ("background_action", "guide_marker",
                               "dry_run_action", "instant_command",
                               "command_batch", "latency_metrics",
                               "screen_stream_start",
                               "screen_stream_poll",
                               "screen_stream_stop")}
            old = sorted(set(scope or []) - assist)
            if scope is not None and current == old:
                rec["desired_scope"] = scope
                changed += 1
        if changed:
            self.store.save()
        return changed

    def set_target_version(self, machine_id: str, version) -> bool:
        """Đặt bản client đích Quản trị viên muốn máy nâng cấp tới (None = xóa).
        Trả False nếu không tìm thấy máy."""
        rec = self._machines().get(machine_id)
        if not rec:
            return False
        rec["target_version"] = (str(version).strip() or None) if version is not None else None
        self.store.save()
        return True

    def set_upgrade_status(self, machine_id: str, status: str) -> bool:
        """Cập nhật trạng thái nâng cấp client báo về: "" | "downloading" |
        "applying" | "done" | "failed" | "restarting" | "cancelled"
        (1.4.2: admin hủy target / platform guard chặn target cũ —
        trước đây "cancelled" bị từ chối nên status kẹt ở "applying"
        dù target đã xóa). Trạng thái lạ bị bỏ qua (trả False).
        Trả False nếu không tìm thấy máy."""
        if status not in ("", "downloading", "applying", "done", "failed",
                          "restarting", "cancelled"):
            return False
        rec = self._machines().get(machine_id)
        if not rec:
            return False
        rec["upgrade_status"] = status
        rec["upgrade_status_at"] = _now()
        self.store.save()
        return True

    def machines_with_target(self, version: str):
        """Danh sách machine_id đang có target_version == version
        (dùng để chặn xóa gói đang là đích nâng cấp)."""
        return [m_id for m_id, rec in self._machines().items()
                if rec.get("target_version") == version]

    def heartbeat(self, machine_id: str, version: str = "",
                  agent_connected: bool = False, ip: str = ""):
        rec = self._machines().get(machine_id)
        if not rec:
            return None
        rec["last_heartbeat"] = _now()
        if version:
            rec["version"] = version
        rec["agent_connected"] = bool(agent_connected)
        if ip:
            rec["last_ip"] = ip
        self.store.save()
        return rec

    def set_status(self, machine_id: str, status: str, by: str = "",
                   scope_profile: str = None) -> bool:
        """Đổi trạng thái máy: pending/approved/rejected/revoked.
        Chỉ dashboard/CLI (quản trị) được gọi, không phải máy tự đổi.

        Duyệt máy (1.3.3): gán desired_scope theo scope_profile —
        mặc định "full" (toàn bộ tool) khi không truyền profile,
        "restricted" = scope thu hẹp 62 tool cũ. Profile lạ ->
        ValueError (dashboard trả 400), máy giữ nguyên trạng thái.
        Từ chối/thu hồi không đụng scope đã gán."""
        if status not in ("pending", "approved", "rejected", "revoked"):
            return False
        scope = None
        if status == "approved":
            scope = scope_for_profile(scope_profile)
            if scope is None:
                raise ValueError(
                    f"scope_profile khong hop le: {scope_profile!r} "
                    "(chi 'full' hoac 'restricted')")
        elif scope_profile not in (None, "") \
                and scope_for_profile(scope_profile) is None:
            raise ValueError(
                f"scope_profile khong hop le: {scope_profile!r} "
                "(chi 'full' hoac 'restricted')")
        rec = self._machines().get(machine_id)
        if not rec:
            return False
        rec["status"] = status
        if status == "approved":
            rec["approved_by"] = by or "admin"
            rec["approved_at"] = _now()
            rec["scope_profile"] = scope_profile or DEFAULT_SCOPE_PROFILE
            rec["desired_scope"] = scope
        self.store.save()
        return True

    def rotate_secret(self, machine_id: str, new_secret: str) -> bool:
        """Xoay secret của máy (1.2.2).

        Secret cũ KHÔNG chết ngay: nó còn hiệu lực trong grace 24h để
        máy đang chạy kịp lấy secret mới (xem verify_machine_grace).
        Đặt rotation_required=True để client biết phải tự xoay khi nối
        lại. Trả False nếu không tìm thấy máy."""
        rec = self._machines().get(machine_id)
        if not rec:
            return False
        now = _now()
        rec["previous_secret_sha256"] = str(rec.get("secret_sha256", ""))
        rec["previous_secret_expires_at"] = now + ROTATED_SECRET_GRACE_SECONDS
        rec["secret_sha256"] = sha256(new_secret)
        rec["credential_rotated_at"] = now
        rec["rotation_required"] = True
        self.store.save()
        return True

    def complete_rotation(self, machine_id: str) -> bool:
        """Máy đã lấy secret mới xong: tắt cờ rotation_required và xóa
        secret cũ (hết grace sớm). Trả False nếu không tìm thấy máy."""
        rec = self._machines().get(machine_id)
        if not rec:
            return False
        rec["rotation_required"] = False
        rec["previous_secret_sha256"] = ""
        rec["previous_secret_expires_at"] = 0
        self.store.save()
        return True

    def restore(self, machines: dict) -> int:
        """Thay toàn bộ registry bằng dict machines (đã validate ở ngoài,
        xem server_ops.validate_registry_data). Ghi đĩa ngay.
        Trả số máy đã khôi phục."""
        self.store.data["machines"] = dict(machines)
        # Giữ mốc reg_no_seq không thấp hơn số lớn nhất trong dữ liệu
        # khôi phục, để số đăng ký không bị tái dùng sau restore.
        try:
            best = int(self.store.data.get("reg_no_seq") or 0)
        except (TypeError, ValueError):
            best = 0
        for rec in machines.values():
            try:
                n = int((rec or {}).get("reg_no") or 0)
            except (TypeError, ValueError):
                n = 0
            if n > best:
                best = n
        self.store.data["reg_no_seq"] = best
        self.store.save()
        return len(machines)

    def pending_count(self) -> int:
        """Số máy đang ở trạng thái pending (dùng chặn enroll ồ ạt)."""
        return sum(1 for r in self._machines().values()
                   if r.get("status") == "pending")

    def duplicate_names(self):
        """Tên máy bị trùng (không phân biệt hoa/thường): trả danh sách
        tên (dạng tên đầu tiên gặp) có từ 2 máy trở lên — dashboard dùng
        để cảnh báo admin khỏi duyệt nhầm máy giả (R1)."""
        seen = {}
        for rec in self._machines().values():
            name = str(rec.get("name", "")).strip()
            if not name:
                continue
            key = name.lower()
            seen.setdefault(key, (name, 0))
            seen[key] = (seen[key][0], seen[key][1] + 1)
        return [name for name, count in seen.values() if count >= 2]

    def delete(self, machine_id: str) -> bool:
        if machine_id in self._machines():
            del self._machines()[machine_id]
            self.store.save()
            return True
        return False

    def is_online(self, rec, now: int = None) -> bool:
        if not rec:
            return False
        if now is None:
            now = _now()
        last = int(rec.get("last_heartbeat", 0))
        return last > 0 and (now - last) <= HEARTBEAT_TIMEOUT_SECONDS

    def public(self, rec, now: int = None):
        """Bản ghi máy đã lược bỏ secret (dùng trả cho MCP/dashboard).
        Không bao giờ chứa secret_sha256 hay secret thô."""
        if not rec:
            return None
        return {
            "machine_id": rec.get("machine_id"),
            "name": rec.get("name"),
            "reg_no": rec.get("reg_no"),
            "version": rec.get("version", ""),
            "status": rec.get("status"),
            "online": self.is_online(rec, now),
            "last_heartbeat": rec.get("last_heartbeat", 0),
            "last_ip": rec.get("last_ip", ""),
            "agent_connected": bool(rec.get("agent_connected", False)),
            "created_at": rec.get("created_at", 0),
            "approved_at": rec.get("approved_at", 0),
            # Field 1.1 (Nấc 2) — không bao giờ chứa secret.
            "client_version": rec.get("client_version", ""),
            "reported_tools": list(rec.get("reported_tools") or []),
            "desired_scope": rec.get("desired_scope"),
            # Field 1.3.3: profile scope lúc duyệt (full/restricted/
            # custom; None = chưa duyệt).
            "scope_profile": rec.get("scope_profile"),
            "target_version": rec.get("target_version"),
            "upgrade_status": rec.get("upgrade_status", ""),
            "upgrade_status_at": rec.get("upgrade_status_at", 0),
            "last_seen_scope_at": rec.get("last_seen_scope_at", 0),
            # Field 1.2.2 (xoay secret) — không bao giờ chứa secret/hash.
            "credential_created_at": rec.get("credential_created_at", 0),
            "credential_rotated_at": rec.get("credential_rotated_at", 0),
            "rotation_required": bool(rec.get("rotation_required", False)),
        }

    def list_public(self):
        now = _now()
        return [self.public(r, now) for r in self._machines().values()]
