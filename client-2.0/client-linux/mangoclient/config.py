"""Cấu hình client Linux 2.2.2 (file server-client.json).

File này nằm ở ~/.config/MangoClient/server-client.json
(chuẩn XDG trên Linux), do install.sh tạo ra. Cùng cấu trúc với bản
Windows 2.2.1 để Server không phải đổi gì; khác biệt: secret lưu trong
Secret Service qua `secret-tool` (thay vì DPAPI), fallback file cấu
hình quyền 600, scope mặc định chỉ gồm tool Linux thật sự chạy được
(xem DEFAULT_ALLOWED_TOOLS bên dưới).

KHÔNG BAO GIỜ ghi mật khẩu Linux / mật khẩu chủ vào file này.
Local MCP Bearer (client secret của MangoMCP trên máy) đọc từ biến môi
trường MANGO_LOCAL_BEARER lúc chạy, không lưu vào file.

Bảo mật 2.2.1:
- `machine_secret` KHÔNG lưu plaintext nữa: trên Linux nó được lưu
  trong Secret Service của user (gnome-keyring / KWallet — chỉ tài
  khoản/máy đó đọc được, qua lệnh `secret-tool`), trong file chỉ còn
  con trỏ "secret-service:com.mango.client:machine_secret". File
  plaintext cũ vẫn đọc được và tự migrate sang Secret Service khi
  client chạy lần đầu (xem mangoclient.agent). Nếu Secret Service
  không dùng được (chưa cài gnome-keyring, chạy qua SSH không có
  D-Bus, không có `secret-tool`), client tự rơi về lưu plaintext
  trong server-client.json — file này được chmod 600 (chỉ user đọc
  được) — kèm cảnh báo rõ ràng; vẫn chạy được, chỉ kém an toàn hơn.
- Scope mặc định THU HẸP (40 tool): nhóm `read` (chỉ đọc) + một số
  tool `control` thật sự cần để điều khiển máy từ xa. Các tool nguy
  hiểm (powershell, run_command, registry_set, user_add, ghi/xóa file,
  quản trị) KHÔNG có trong mặc định — chủ máy bật tay khi cần (sửa
  server-client.json hoặc đặt scope trên dashboard). Máy cũ đã cài
  giữ nguyên scope cũ trong file của nó; muốn thu hẹp thì đặt scope
  trên dashboard hoặc xóa `server_allowed_tools` khỏi file rồi chạy
  lại client.
- `use_tls=false` chỉ cho phép với host localhost/IP LAN. Host public
  mà tắt TLS thì client từ chối nối (secret sẽ đi plaintext).
"""

import json
import os
import time
from pathlib import Path

from mangoclient import VERSION as CLIENT_VERSION

try:
    from mangoengine.secretstore import (
        decrypt_if_protected, is_available as _secretstore_available,
        is_protected, protect as _secretstore_protect)
except Exception:  # mangoengine chua co secretstore — chay kieu cu
    _secretstore_available = lambda: False  # noqa: E731
    _secretstore_protect = None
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
# Nhóm `control` (28 tool, chỉ giữ những cái thật sự cần để ĐIỀU KHIỂN
# máy từ xa — chuột/bàn phím/mở app/quản lý cửa sổ):
#   - Chuột/bàn phím cơ bản: mouse_click, mouse_move, mouse_scroll,
#     keyboard_type, keyboard_hotkey, send_keys, scroll_at.
#   - Bản desktop-automation tương ứng (dashboard/agent dùng):
#     desktop_click, desktop_double_click, desktop_right_click,
#     desktop_type, desktop_press, desktop_scroll.
#   - Mở app/file: open_path, desktop_launch, launch_application,
#     activate_or_launch.
#   - Quản lý cửa sổ: focus_window, desktop_focus_window, close_window,
#     set_window_state, wait_for_window, desktop_wait.
#   - Dán chữ: clipboard_set_text, desktop_clipboard_set.
#   - Nhìn/hiện thông báo: snapshot, notify_on_screen, set_busy_overlay.
#
# KHÔNG có trong mặc định (bật tay khi cần, và chỉ khi thật sự cần):
#   - powershell, run_command (chạy lệnh tùy ý = RCE).
#   - kill_process, terminate_process (diệt tiến trình).
#   - write_text_file, copy_file, move_file, delete_file (ghi/xóa file).
#   - registry_get, registry_set, control_login, control_logout,
#     user_add, user_remove, user_set_default, switch_user,
#     auto_logon_enable, auto_logon_disable, config_set_user_password
#     (quản trị máy / tài khoản / mật khẩu).
#   - UI automation sâu: ui_click, ui_set_text, set_control_text,
#     click_control, click_label, multi_click, mouse_drag, mouse_path,
#     desktop_set_value, desktop_clear, desktop_select, desktop_toggle,
#     input_sequence, wait_for_pixel, set_display_resolution.
#   - run_workflow, save_workflow, run_saved_workflow, delete_workflow
#     (chạy/lưu workflow tự động).
#   - tunnel_info (Shell Tunnel đã gỡ khỏi Client 2.x).
# Scope mac dinh Linux 2.2.2: 40 tool (23 read + 17 control) — CHI
# NHUNG TOOL LINUX THAT SU CHAY DUOC. So voi scope Windows (62 tool),
# da LOAI:
# - 17 tool desktop_* (can agent-desktop.exe, chi co tren Windows).
# - find_text_on_screen, read_window_text (can tesseract; chua cai san
#   tren Ubuntu — cai bang `sudo apt install tesseract` roi bat tay tren
#   dashboard neu can).
# - set_busy_overlay (MangoOverlay.exe, chi co tren Windows).
# - ui_get_text (click/doc UI theo ten chua ho tro; dung ui_find).
# - auto_logon_status (can doc cau hinh GDM, chua on dinh).
#
# Nhom `read` (23 tool, giu HET tool doc that su chay duoc):
#   xem trang thai may, thong so, tien trinh, cua so, man hinh, file
#   (chi doc), clipboard (chi doc), cay UI (chi doc, X11), danh sach user.
#
# Nhom `control` (17 tool, chi giu nhung cai that su can de DIEU KHIEN
# may tu xa — chuot/ban phim/mo app/quan ly cua so):
#   - Chuot/ban phim co ban: mouse_click, mouse_move, mouse_scroll,
#     keyboard_type, keyboard_hotkey, send_keys, scroll_at.
#   - Mo app/file: open_path, launch_application, activate_or_launch.
#   - Quan ly cua so: focus_window, close_window, set_window_state,
#     wait_for_window.
#   - Dan chu: clipboard_set_text. Nhin/hien thong bao: snapshot,
#     notify_on_screen. Chum hanh dong: input_sequence.
#
# KHONG co trong mac dinh (bat tay khi can, va chi khi that su can) —
# giong ban Windows/macOS:
#   - powershell, run_command (chay lenh tuy y = RCE).
#   - kill_process, terminate_process (diet tien trinh).
#   - write_text_file, copy_file, move_file, delete_file (ghi/xoa file).
#   - registry_get, registry_set, control_login, control_logout,
#     user_add, user_remove, user_set_default, switch_user,
#     auto_logon_enable, auto_logon_disable, config_set_user_password
#     (quan tri may / tai khoan / mat khau — hau het la stub tren Linux).
#   - UI automation sau: ui_click, ui_set_text, find_controls,
#     click_control, set_control_text, get_control_text, click_label,
#     multi_click, mouse_drag, mouse_path, set_display_resolution
#     (chua ho tro tren Linux; mouse_drag/mouse_path that ra chay duoc
#     nhung chua dua vao mac dinh de dong bo voi ban Windows/macOS).
#   - run_workflow, save_workflow, run_saved_workflow, delete_workflow
#     (chay/luu workflow tu dong).
# Luu y Linux: chuot/ban phim/cua so can phien X11 (xdotool/wmctrl);
# tren Wayland, xdotool chi dieu khien duoc app XWayland (xem
# README-linux.md). screenshot can gnome-screenshot/scrot/grim/import;
# clipboard can xclip/xsel (X11) hoac wl-clipboard (Wayland).
DEFAULT_ALLOWED_TOOLS = [
    # read (23)
    "clipboard_get_text", "control_status", "count_color_on_screen",
    "display_inventory", "find_color_on_screen", "get_pixel_color",
    "list_directory", "list_processes", "list_windows", "list_workflows",
    "lock_status", "mango_status", "read_text_file", "screenshot",
    "screen_preview", "search_files", "stat_file", "system_info",
    "ui_find", "ui_tree", "user_list", "snapshot", "wait_for_pixel",
    # control co ban (17)
    "activate_or_launch", "clipboard_set_text", "close_window",
    "focus_window", "keyboard_hotkey", "keyboard_type",
    "launch_application", "mouse_click", "mouse_move", "mouse_scroll",
    "notify_on_screen", "open_path", "scroll_at", "send_keys",
    "set_window_state", "input_sequence", "wait_for_window",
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
    # selfheal.DEFAULTS. Tren Linux khong co supervisor nen 2 nguong
    # heartbeat_stale/server_stale chi de tham chieu, khong co ben nao
    # doc file heartbeat de hanh dong (systemd user service chi khoi
    # dong lai khi process crash).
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

    def _load(self):
        try:
            if self.path.exists():
                raw = self.path.read_text(encoding="utf-8-sig")
                if raw.strip():
                    data = json.loads(raw)
                    merged = dict(DEFAULT_CONFIG)
                    merged.update(data)
                    return merged
        except Exception:
            pass
        return dict(DEFAULT_CONFIG)

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.path)

    # -- machine_secret (2.2.1: Secret Service) ------------------------
    def get_machine_secret(self) -> str:
        """Secret may (da giai ma). File plaintext cu van doc duoc
        (de migrate); con tro Secret Service tren may khong co
        Secret Service thi tra nguyen (nguoi goi se that bai xac
        thuc — dung, khong tu bien no thanh plaintext)."""
        value = self.data.get("machine_secret", "") or ""
        if not value:
            return ""
        plain, _was_protected = decrypt_if_protected(value)
        return plain

    def set_machine_secret(self, secret: str):
        """Luu secret may moi. Tren Linux: ghi vao Secret Service truoc
        khi ghi file (chi con tro "secret-service:..." nam trong JSON).
        Neu Secret Service khong dung duoc (chua cai gnome-keyring /
        khong co D-Bus / khong co `secret-tool`) thi roi ve luu
        plaintext trong file cau hinh quyen 600 kem canh bao ro rang —
        client van chay duoc, chi kem an toan hon (giong hanh vi cu
        tren may khong co Secret Service)."""
        if _secretstore_available() and _secretstore_protect is not None:
            try:
                self.data["machine_secret"] = _secretstore_protect(secret)
            except Exception as exc:
                print(f"Canh bao: khong luu duoc secret vao Secret Service ({exc}) — "
                      "luu plaintext trong server-client.json (kem an toan hon).")
                self.data["machine_secret"] = secret
        else:
            print("Canh bao: Secret Service khong co san (can `secret-tool` + "
                  "gnome-keyring/KWallet) — luu secret plaintext trong "
                  "server-client.json (file quyen 600, kem an toan hon).")
            self.data["machine_secret"] = secret
        self.data["secret_created_at"] = int(time.time())

    def secret_is_protected(self) -> bool:
        """Secret trong file da duoc bao ve (Secret Service) chua."""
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

