"""Cấu hình client macOS 2.2.4 (file server-client.json).

File này nằm ở ~/Library/Application Support/MangoClient/server-client.json
(chuẩn macOS), do install.sh tạo ra. Cùng cấu trúc với bản Windows 2.2.1
để Server không phải đổi gì; khác biệt: secret lưu trong Keychain macOS
(thay vì DPAPI), scope mặc định chỉ gồm tool macOS thật sự chạy được
(xem DEFAULT_ALLOWED_TOOLS bên dưới).

KHÔNG BAO GIỜ ghi mật khẩu Windows / mật khẩu chủ vào file này.
Local MCP Bearer (client secret của MangoMCP trên máy) đọc từ biến môi
trường MANGO_LOCAL_BEARER lúc chạy, không lưu vào file.

Bảo mật 2.2.1:
- `machine_secret` KHÔNG lưu plaintext nữa: trên macOS nó được lưu
  trong Keychain của user (chỉ tài khoản/máy đó đọc được), trong file
  chỉ còn con trỏ "keychain:com.mango.client:machine_secret". File
  plaintext cũ vẫn đọc được và tự migrate sang Keychain khi client
  chạy lần đầu (xem mangoclient.agent). Nếu Keychain không dùng được
  (chạy qua SSH / Keychain khóa / không có GUI), client tự rơi về lưu
  plaintext kèm cảnh báo rõ ràng — vẫn chạy được, chỉ kém an toàn hơn.
- Scope mặc định FULL macOS (99 tool từ 2.3.0: 86 cũ + 13 Assist): toàn bộ tool macOS
  thật sự chạy được, gồm run_command và ghi/xóa file (xem
  DEFAULT_ALLOWED_TOOLS). Máy pending không gọi được tool nào cho
  tới khi admin duyệt trên dashboard; từ Server 1.3.3 lúc duyệt
  Server gán desired_scope theo profile (Full mặc định /
  Restricted 62 tool) ghi đè scope trong file này.
- `use_tls=false` chỉ cho phép với host localhost/IP LAN. Host public
  mà tắt TLS thì client từ chối nối (secret sẽ đi plaintext).
"""
import json
import os
import time
from pathlib import Path

from mangoclient import VERSION as CLIENT_VERSION

try:
    from mangoengine.keychain import (decrypt_if_protected, is_available as
                                      _keychain_available, is_protected,
                                      protect as _keychain_protect)
except Exception:  # mangoengine chua co keychain — chay kieu cu
    _keychain_available = lambda: False  # noqa: E731
    _keychain_protect = None
    is_protected = lambda v: False  # noqa: E731

    def decrypt_if_protected(value):
        return value, False


# Scope mặc định 2.2.1: 62 tool (34 read + 28 control).
#
# Nhóm `read` (34 tool, giữ HẾT — chỉ đọc, không đổi trạng thái máy;
#   tunnel_info đã gỡ cùng Shell Tunnel):
#   xem trạng thái máy, thông số, tiến trình, cửa sổ, màn hình, file
#   (chỉ đọc), clipboard (chỉ đọc), cây UI (chỉ đọc), danh sách user.
#
# Nhom `control` (2.2.3): dieu khien may tu xa. Tu 2.2.3 mo
# them: run_command, ghi/xoa file, kill_process, desktop_* (21 tool),
# ui_click/ui_set_text/ui_get_text/find_controls, registry_get/set
# (qua `defaults`), set_display_resolution (qua displayplacer),
# control_login/control_logout. Quyen mac dinh cua client (config
# goc) cho phep tat ca nhom nay; dashboard van co the thu hep scope
# bang desired_scope (xem agent.py apply_desired_scope).
#
# KHONG co trong mac dinh (chi la stub PLATFORM_UNSUPPORTED tren
# macOS, khong co cach that hop ly):
#   - powershell (dung run_command voi shell='zsh'/'bash').
#   - set_busy_overlay (overlay Windows-only).
#   - click_control, click_label, multi_click, set_control_text,
#     get_control_text (can Win32 handle; dung ui_click/ui_find
#     + mouse_click thay the).
#   - user_add, user_remove, user_set_default, switch_user,
#     auto_logon_enable, auto_logon_disable, config_set_user_password
#     (can mat khau/root/SecureToken; khong bao gio gui mat khau qua
#     Mango - dung run_command voi sudo khi that su can).
#   - tunnel_info (Shell Tunnel da go tu 2.2.1).
#
# Scope mac dinh macOS 2.3.0: 99 tool (86 cu + 13 Assist).
# Bao mat: run_command = RCE va ghi/xoa file nay mo theo lenh truc
# tiep cua sep Jun ("lam het", 2026-12-05); chi mo khi that su can,
# va dashboard co the thu hep lai bang desired_scope.
#
DEFAULT_ALLOWED_TOOLS = [
    "clipboard_get_text", "control_status", "count_color_on_screen", "display_inventory",
    "find_color_on_screen", "get_pixel_color", "list_directory", "list_processes",
    "list_windows", "list_workflows", "lock_status", "mango_status",
    "read_text_file", "screenshot", "screen_preview", "search_files",
    "stat_file", "system_info", "ui_find", "ui_tree",
    "user_list", "snapshot", "wait_for_pixel", "activate_or_launch",
    "clipboard_set_text", "close_window", "focus_window", "keyboard_hotkey",
    "keyboard_type", "launch_application", "mouse_click", "mouse_move",
    "mouse_scroll", "notify_on_screen", "open_path", "scroll_at",
    "send_keys", "set_window_state", "input_sequence", "wait_for_window",
    # 2.2.3: them 46 tool
    # run_command / file / process (group A)
    "run_command", "write_text_file", "copy_file", "move_file",
    "delete_file", "kill_process", "terminate_process", "mouse_drag",
    "mouse_path", "find_text_on_screen", "read_window_text", "save_workflow",
    "run_workflow", "run_saved_workflow", "delete_workflow", "auto_logon_status",
    # control_login / control_logout
    "control_login", "control_logout",
    # desktop_* (21 tool, that tren macOS)
    "desktop_status", "desktop_snapshot", "desktop_find", "desktop_get",
    "desktop_click", "desktop_double_click", "desktop_right_click", "desktop_type",
    "desktop_set_value", "desktop_clear", "desktop_select", "desktop_toggle",
    "desktop_scroll", "desktop_press", "desktop_launch", "desktop_list_apps",
    "desktop_list_windows", "desktop_focus_window", "desktop_wait", "desktop_clipboard_get",
    "desktop_clipboard_set",
    # UI Automation that (qua Accessibility)
    "ui_click", "ui_set_text", "ui_get_text", "find_controls",
    # registry qua defaults + do phan giai
    "registry_get", "registry_set", "set_display_resolution",
    # Assist 2.3.0
    "assist_status", "assist_mode_set", "assist_stop", "assist_confirm", "background_action", "guide_marker", "dry_run_action", "instant_command", "command_batch", "screen_stream_start", "screen_stream_poll", "screen_stream_stop", "latency_metrics",
]
# Secret máy xoay định kỳ (2.2.1): client tự xin secret mới khi secret
# hiện tại quá 90 ngày, hoặc khi Server báo rotation_required.
SECRET_ROTATION_DAYS = 90

DEFAULT_CONFIG = {
    # 2.1.9: server_host mac dinh DE TRONG — khong con host mac dinh cua
    # rieng ai nua. Installer luon ghi host tuong minh vao
    # server-client.json (ban chuan truyen -ServerHost, ban CustomHost lay
    # host nguoi cai nhap); neu file cau hinh thieu host thi client bao
    # loi ro rang chu khong tu noi ve mot Server mac dinh nao.
    "server_host": "",
    "server_port": 8443,
    "use_tls": True,
    "machine_name": "",
    "machine_id": "",
    "machine_secret": "",
    # 2.2.1: thoi diem secret hien tai duoc tao/xoay (epoch). Client
    # dung de tu xoay dinh ky (90 ngay). 0 = khong ro (may cu) -> coi
    # nhu da qua han, xoay ngay khi noi Server lan dau.
    "secret_created_at": 0,
    "client_version": CLIENT_VERSION,
    "server_allowed_tools": list(DEFAULT_ALLOWED_TOOLS),
    "heartbeat_seconds": 30,
    "call_timeout_seconds": 60,
    # 2.2.1: khoa cong khai Ed25519 cua Server (PEM), lay lan dau qua
    # GET /api/packages/signing-key (TOFU) roi pin lai trong file nay.
    # Goi nang cap chi duoc ap dung khi chu ky verify duoc bang khoa
    # nay. Doi khoa Server -> xoa field nay, client lay lai khoa moi.
    "signing_key_pem": "",
    # 2.2.2: tu sua loi (self-healing), port tu MangoMCP 0.15.0 — xem
    # mangoclient/selfheal.py. "selfheal": dict cac nguong
    # (no_ack_seconds, check_seconds, max_failures_before_fallback/
    # escalate, local_engine_max_failures, heartbeat_stale_seconds,
    # server_stale_escalate_seconds); de trong = dung mac dinh trong
    # selfheal.DEFAULTS. Tren Mac khong co supervisor nen 2 nguong
    # heartbeat_stale/server_stale chi de tham chieu, khong co ben nao
    # doc file heartbeat de hanh dong (launchd chi khoi dong lai khi
    # process crash).
    "selfheal": {},
    # 2.2.2: danh sach URL WS du phong (vd ["wss://backup-host:8443/ws"]).
    # Client thu theo thu tu khi endpoint chinh that bai lien tiep
    # (xem ServerLink.run_forever). De trong = chi thu endpoint chinh
    # (quyet dinh cua sep Jun: khong co server du phong).
    "server_fallback_urls": [],
}


def _is_local_host(host: str) -> bool:
    """Host co phai localhost / IP LAN khong (duoc phep tat TLS)."""
    host = (host or "").strip().lower().rstrip(".")
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    if host.endswith(".local"):
        return True
    if host.startswith("192.168.") or host.startswith("10."):
        return True
    if host.startswith("172."):
        try:
            second = int(host.split(".")[1])
            if 16 <= second <= 31:
                return True
        except (ValueError, IndexError):
            pass
    if host.startswith("169.254."):
        return True
    return False


class ClientConfig:
    def __init__(self, path):
        self.path = Path(path)
        self.data = self._load()
        if self._migrate_scope(self.data):
            self.save()

    def _load(self):
        data = {}
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            pass
        except Exception:
            pass
        merged = dict(DEFAULT_CONFIG)
        merged.update(data)
        if not merged.get("server_host"):
            raise RuntimeError(
                "Thieu server_host trong server-client.json. Chay install.sh de tao file cau hinh.")
        return merged

    def _migrate_scope(self, merged):
        """Mo rong scope cua config cu len scope mac dinh moi (2.2.3).

        Chi config TRUOC 2.2.3 (scope 40 tool) moi duoc mo rong them
        46 tool mac dinh, khong xoa tool nao nguoi dung da tu chinh.
        Config 2.2.3 tro len (ke ca khi len 2.2.4) KHONG mo rong lai:
        scope co the da bi dashboard thu hep bang desired_scope, mo
        rong lai se tu mo lai tool nguy hiem. Cac ban do chi cap nhat
        client_version trong file.
        """
        stored_version = str(merged.get("client_version") or "")
        if stored_version == CLIENT_VERSION:
            return False
        def _ver(s):
            try:
                return tuple(int(x) for x in s.split(".") if x != "")
            except ValueError:
                return ()
        if _ver(stored_version) < (2, 2, 3):
            stored_scope = merged.get("server_allowed_tools")
            if isinstance(stored_scope, list):
                missing = [t for t in DEFAULT_ALLOWED_TOOLS
                           if t not in stored_scope]
                if missing:
                    merged["server_allowed_tools"] = list(stored_scope) + missing
        merged["client_version"] = CLIENT_VERSION
        return True

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, self.path)

    # -- machine_secret (2.2.1: Keychain) ------------------------------
    def get_machine_secret(self) -> str:
        """Secret may (da giai ma). File plaintext cu van doc duoc
        (de migrate); con tro Keychain tren may khong co Keychain thi
        tra nguyen (nguoi goi se that bai xac thuc — dung, khong tu
        bien no thanh plaintext)."""
        value = self.data.get("machine_secret", "") or ""
        if not value:
            return ""
        plain, _was_protected = decrypt_if_protected(value)
        return plain

    def set_machine_secret(self, secret: str):
        """Luu secret may moi. Tren macOS: ghi vao Keychain truoc khi
        ghi file (chi con tro "keychain:..." nam trong JSON). Neu
        Keychain khong dung duoc (chay qua SSH / Keychain khoa /
        khong co GUI) thi roi ve luu plaintext kem canh bao ro rang —
        client van chay duoc, chi kem an toan hon (giong hanh vi cu
        tren may khong co Keychain)."""
        if _keychain_available() and _keychain_protect is not None:
            try:
                self.data["machine_secret"] = _keychain_protect(secret)
            except Exception as exc:
                print(f"Canh bao: khong luu duoc secret vao Keychain ({exc}) — "
                      "luu plaintext trong server-client.json (kem an toan hon).")
                self.data["machine_secret"] = secret
        else:
            print("Canh bao: Keychain khong co san — luu secret plaintext "
                  "trong server-client.json (kem an toan hon).")
            self.data["machine_secret"] = secret
        self.data["secret_created_at"] = int(time.time())

    def secret_is_protected(self) -> bool:
        """Secret trong file da duoc bao ve (Keychain) chua."""
        return is_protected(self.data.get("machine_secret", "") or "")

    def secret_age_days(self) -> float:
        """So ngay tu khi secret hien tai duoc tao/xoay. 0 = khong ro
        (may cu chua co secret_created_at) -> tra vo cuc de client
        xoay ngay khi noi Server lan dau."""
        created = int(self.data.get("secret_created_at") or 0)
        if not created:
            return float("inf")
        return (time.time() - created) / 86400.0

    @property
    def enrolled(self) -> bool:
        return bool(self.data.get("machine_id")) and bool(self.get_machine_secret())

    # -- URL (2.2.1: cam tat TLS voi host public) ----------------------
    def _check_tls(self):
        """Bao loi neu use_tls=false ma host la public (secret se di
        plaintext qua mang). Chi localhost/IP LAN duoc tat TLS."""
        if not self.data.get("use_tls", True):
            host = str(self.data.get("server_host", ""))
            if not _is_local_host(host):
                raise ValueError(
                    "use_tls=false chi duoc voi host localhost/IP LAN; "
                    f"host '{host}' la public — bat TLS (use_tls=true) "
                    "de secret khong di plaintext qua mang")

    @property
    def server_ws_url(self) -> str:
        self._check_tls()
        scheme = "wss" if self.data.get("use_tls", True) else "ws"
        return f"{scheme}://{self.data['server_host']}:{self.data['server_port']}/ws"

    def ws_url_candidates(self):
        """[URL chinh] + cac URL du phong hop le (ws:// hoac wss://),
        theo dung thu tu thu. URL chinh loi thi khong dua vao danh
        sach (client se dung endpoint chinh mac dinh). Canh bao URL
        sai chi in 1 lan (ham nay duoc goi moi 5s boi heartbeat)."""
        urls = []
        try:
            urls.append(self.server_ws_url)
        except Exception:
            pass
        warned = getattr(self, "_warned_bad_fallback", None)
        if warned is None:
            warned = self._warned_bad_fallback = set()
        for raw in self.data.get("server_fallback_urls") or []:
            url = str(raw or "").strip()
            if not url:
                continue
            if not url.startswith(("ws://", "wss://")):
                # URL du phong sai dinh dang: bo qua thay vi crash client.
                if url not in warned:
                    warned.add(url)
                    print(f"Canh bao: bo qua server_fallback_urls sai: {url}")
            elif url not in urls:
                urls.append(url)
        return urls

    @property
    def server_enroll_url(self) -> str:
        self._check_tls()
        scheme = "https" if self.data.get("use_tls", True) else "http"
        return f"{scheme}://{self.data['server_host']}:{self.data['server_port']}/api/enroll"

    def server_package_download_url(self, version: str) -> str:
        """URL tải gói nâng cấp client (1.1, §4.2)."""
        self._check_tls()
        scheme = "https" if self.data.get("use_tls", True) else "http"
        return (f"{scheme}://{self.data['server_host']}:"
                f"{self.data['server_port']}/api/packages/{version}/download")

    @property
    def server_signing_key_url(self) -> str:
        """URL lấy khóa công khai Ed25519 của Server (2.2.1)."""
        self._check_tls()
        scheme = "https" if self.data.get("use_tls", True) else "http"
        return (f"{scheme}://{self.data['server_host']}:"
                f"{self.data['server_port']}/api/packages/signing-key")

    @property
    def server_rotate_secret_url(self) -> str:
        """URL máy tự xoay secret (2.2.1)."""
        self._check_tls()
        scheme = "https" if self.data.get("use_tls", True) else "http"
        return (f"{scheme}://{self.data['server_host']}:"
                f"{self.data['server_port']}/api/machine/rotate-secret")

    @property
    def client_version(self) -> str:
        # Bản đang CHẠY (code) mới là sự thật — file server-client.json có
        # thể còn ghi bản cũ (vd sau khi nâng cấp mà chưa lưu lại file),
        # báo bản cũ sẽ làm Server gửi lệnh nâng cấp lặp vô hạn (1.1.3).
        return CLIENT_VERSION

    @property
    def allowed_tools(self):
        return set(self.data.get("server_allowed_tools", []) or [])

