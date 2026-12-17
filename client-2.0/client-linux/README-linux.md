# Mango Client Linux (Ubuntu) 2.2.3

Client Linux cho Mango Server — cùng giao thức với bản Windows 2.2.1
(enroll không cần mã — máy mới chờ duyệt trên dashboard;
mã đăng ký chỉ là tùy chọn cho Server cũ, WebSocket WSS + xác thực machine_id/secret,
heartbeat 30s, scope theo máy, tự xoay secret 90 ngày, nâng cấp có
verify chữ ký Ed25519), chỉ khác tầng máy: secret lưu trong Secret
Service (`secret-tool`), engine chạy bằng lệnh Linux, cài đặt bằng
systemd user service. Tự sửa lỗi (self-heal) đã port từ MangoMCP
0.15.0 ngay từ bản đầu tiên này.

> **CHƯA ĐƯỢC TEST TRÊN MÁY UBUNTU THẬT.** Bản này được kiểm chứng
> trên Linux (máy dev) bằng: `py_compile` toàn bộ file Python, test
> logic thuần Python (PNG decode, Ed25519, config, dispatch, updater
> script, `system_info`/`user_list`/`run_command` thật trên Linux),
> kiểm tra cú pháp `install.sh`/`uninstall.sh`, chạy thử `install.sh`
> end-to-end với systemd giả lập và `run_client.py --help`. Các lệnh
> cần môi trường desktop thật (xdotool/wmctrl, chụp màn hình,
> Secret Service, systemd user service thật) chưa chạy thử trên
> Ubuntu desktop thật — cài xong hãy làm theo mục "Kiểm tra sau khi
> cài" bên dưới và báo lỗi nếu gặp.

## Yêu cầu

- Ubuntu 22.04+ (hoặc distro Linux khác dùng systemd + Python 3.10+).
- Python 3.10+ (`python3 --version`). Có sẵn trên Ubuntu 22.04+.
- Mạng tới được Mango Server (URL + port, xem dashboard).
- **Không cần mã đăng ký**: client tự enroll, máy mới ở trạng thái
  pending chờ quản trị viên duyệt trên dashboard. Chỉ khi nối
  Server cũ còn bắt mã mới cần `--enroll-token <ma>` (hoặc biến
  môi trường `MANGO_ENROLL_TOKEN`).
- Quyền cài: **không cần sudo** — mọi thứ nằm trong thư mục của user.
- Nên dùng **phiên X11** ("Ubuntu on Xorg" ở màn hình đăng nhập) để
  chuột/bàn phím/cửa sổ điều khiển được đầy đủ (xem mục X11/Wayland).

## Cài đặt (khuyên dùng)

```sh
# 1. Giải nén MangoClient-2.2.3-linux.zip, vào thư mục vừa giải nén.
# 2. Chạy install.sh (thay URL Server thật; KHÔNG cần mã đăng ký):
sh install.sh --server-url https://your-server.example.com:8443
# Server cũ còn bắt mã thì thêm: --enroll-token <ma-dang-ky>
```

Script sẽ:

1. Kiểm tra Linux + Python 3.10+, cài `websockets` + `certifi` nếu thiếu
   (`python3 -m pip install --user ...`).
2. Chép code vào `~/.local/share/MangoClient` (đổi bằng `--install-dir`).
3. Tạo/cập nhật `~/.config/MangoClient/server-client.json`
   (ghi Server URL; **giữ lại** file cũ nếu đã có — cài lại trên máy
   đã enroll thì giữ nguyên machine_id/secret, không enroll lại,
   và xóa `enrollment_token` cũ còn sót) và `chmod 600` file này.
4. Đăng ký systemd user service `mango-client.service` (chạy lúc đăng
   nhập, tự chạy lại khi crash) và chạy client ngay. Máy không chạy
   systemd user (container/WSL cũ) thì script chỉ in hướng dẫn chạy tay.

Sau đó:

```sh
# Xem log:
tail -f ~/.local/share/MangoClient/logs/client.log
# hoặc:
journalctl --user -u mango-client.service -f
```

## Công cụ Linux cần cài thêm (tùy tool muốn dùng)

| Công cụ | Để làm gì | Cài bằng |
|---|---|---|
| **xdotool** | Chuột/bàn phím/cửa sổ (X11) — bắt buộc cho mọi tool điều khiển | `sudo apt install xdotool` |
| **wmctrl** | Liệt kê/điều khiển cửa sổ (ưu tiên hơn xdotool cho cửa sổ) | `sudo apt install wmctrl` |
| **x11-utils** | Cây cửa sổ X11 (`xwininfo`, cho `ui_tree`/`ui_find`) | `sudo apt install x11-utils` |
| **gnome-screenshot** | Chụp màn hình (GNOME/X11) | `sudo apt install gnome-screenshot` |
| **scrot** | Chụp màn hình (mọi desktop X11) | `sudo apt install scrot` |
| **grim** | Chụp màn hình (Wayland/wlroots) | `sudo apt install grim` |
| **imagemagick** | Chụp màn hình (`import`, dự phòng) | `sudo apt install imagemagick` |
| **xclip** / **xsel** | Clipboard (X11) | `sudo apt install xclip` |
| **wl-clipboard** | Clipboard (Wayland) | `sudo apt install wl-clipboard` |
| **gnome-keyring** + **libsecret-tools** | Secret Service (`secret-tool`) | `sudo apt install gnome-keyring libsecret-tools` |
| **libnotify-bin** | Thông báo desktop (`notify-send`) | `sudo apt install libnotify-bin` |
| **x11-xserver-utils** | Đổi độ phân giải (`xrandr`) | `sudo apt install x11-xserver-utils` |
| **tesseract-ocr** | OCR (`find_text_on_screen`/`read_window_text`) | `sudo apt install tesseract-ocr` |
| **pyautogui** | Fallback chuột/bàn phím khi không có xdotool | `pip install pyautogui` |

Chưa cài công cụ thì tool trả lỗi `PLATFORM_UNSUPPORTED` rõ ràng
(kèm lệnh cài) thay vì crash client.

## X11 hay Wayland?

- **X11 ("Ubuntu on Xorg"):** mọi tool điều khiển chạy đầy đủ
  (xdotool/wmctrl/xwininfo, chụp màn hình bằng gnome-screenshot/scrot).
- **Wayland (mặc định Ubuntu 22.04+):** xdotool **chỉ** điều khiển
  được các app chạy qua XWayland; `wmctrl`/`xwininfo` không thấy cửa
  sổ Wayland native; chụp màn hình dùng `grim` (chỉ wlroots — GNOME
  Wayland cần portal, `gnome-screenshot` không chụp được toàn màn
  hình); clipboard dùng `wl-copy`/`wl-paste`.
- Muốn điều khiển đầy đủ: đăng xuất, ở màn hình đăng nhập chọn
  "Ubuntu on Xorg", đăng nhập lại.

## Cài đặt bằng tay (không dùng install.sh)

```sh
# 1. Cài phụ thuộc:
python3 -m pip install --user websockets certifi
sudo apt install xdotool wmctrl gnome-screenshot xclip libsecret-tools

# 2. Chép code:
mkdir -p ~/.local/share/MangoClient
cp -R mangoclient mangoengine run_client.py ~/.local/share/MangoClient/

# 3. Tạo config từ mẫu rồi sửa server_host:
mkdir -p ~/.config/MangoClient
cp server-client.example.json ~/.config/MangoClient/server-client.json
# Sửa "server_host": "your-server.example.com" thành host thật, giữ use_tls=true.
chmod 600 ~/.config/MangoClient/server-client.json

# 4. Enroll lần đầu (KHÔNG cần mã đăng ký — cứ chạy):
python3 ~/.local/share/MangoClient/run_client.py
# Client tự enroll không cần mã, ghi log chờ duyệt; máy mới ở trạng
# thái pending — quản trị viên duyệt trên dashboard thì máy mới
# nhận lệnh được. Server cũ còn bắt mã: thêm --enroll-token <ma>.

# 5. Đăng ký chạy lúc đăng nhập (systemd user service) — chép file
#    mango-client.service mẫu (thay đường dẫn python3/thư mục nếu cần):
mkdir -p ~/.config/systemd/user
cp mango-client.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now mango-client.service
systemctl --user status mango-client.service   # kiểm tra service đang chạy
```

## Kiểm tra sau khi cài (trên máy Ubuntu thật)

```sh
# 1. Client đang chạy + nối Server:
tail -20 ~/.local/share/MangoClient/logs/client.log
#    Phải thấy "Da noi Server." (và "Enroll xong" nếu vừa enroll).
systemctl --user status mango-client.service

# 2. Dashboard: máy hiện online, đúng tên, đúng bản 2.2.3.

# 3. Thử vài tool từ dashboard / Server (sau khi duyệt, scope Full
#    mặc định 72 tool từ Server 1.4.0 (59 cũ + 13 Assist)):
#    - system_info, list_processes, list_windows, screenshot
#    - mouse_move / keyboard_type (sau khi cài xdotool, phien X11)
#    - clipboard_get_text / clipboard_set_text (sau khi cài xclip)
```

## Cập nhật lên bản mới

- **Tự động (khuyên dùng):** quản trị viên upload gói Linux mới lên
  dashboard rồi ra lệnh nâng cấp — client tự tải zip, kiểm SHA-256 +
  chữ ký Ed25519, copy đè code, chạy lại qua systemd
  (`systemctl --user restart mango-client.service`). Không cần làm gì
  trên máy Linux.
- **Bằng tay:** giải nén gói mới, chạy lại `install.sh` (giữ nguyên
  config cũ), hoặc chép đè code vào `~/.local/share/MangoClient` rồi
  `systemctl --user restart mango-client.service`.

## Tự sửa lỗi (self-heal, 2.2.2 — port từ MangoMCP 0.15.0, có ngay từ đầu)

- **Watchdog:** quá 90s không có message nào từ Server (kể cả
  `heartbeat_ack`) thì client tự ép đóng WebSocket để nối lại; ping
  20s/20s. Log bắt đầu bằng `TU SUA:`.
- **Tool treo không kẹt vòng đọc:** message `call` chạy trong tác vụ
  riêng; gọi tool local có timeout 60s (`call_timeout_seconds`).
  Lỗi local 3 lần liên tiếp thì client thử khởi động lại engine
  local (trên Linux engine chạy trong cùng process nên bước này là
  no-op — xem CHANGELOG.md).
- **Nối lại:** backoff 5s → 10s → 30s → 60s; sau 3 lần thất bại liên
  tiếp thì thử từng URL trong `server_fallback_urls` (mặc định rỗng
  — không có server dự phòng, chỉ retry endpoint chính); sau 5 lần
  thì ghi `TU SUA ALERT` nhưng vẫn thử lại mãi, không tự thoát.
- **File heartbeat:** `client-heartbeat.json` nằm cạnh
  `server-client.json`, ghi mới mỗi 5s. Trên Linux **không có
  supervisor** đọc file này — systemd chỉ khởi động lại client khi
  process crash (Restart=on-failure). File chỉ để chẩn đoán bằng tay.
- Đổi ngưỡng: sửa mục `"selfheal"` trong `server-client.json`
  (`no_ack_seconds`, `check_seconds`, `max_failures_before_fallback`,
  `max_failures_before_escalate`) rồi chạy lại client.

## Gỡ cài đặt

```sh
sh uninstall.sh            # hỏi xác nhận trước khi xóa
sh uninstall.sh --force    # xóa ngay
```

Xóa: service systemd, code, config, secret trong Secret Service, log.
Không xóa Python hay `websockets`/`certifi`. **Nhớ xóa máy trên
dashboard nữa.**

## Tool nào chạy được, tool nào chưa (scope mặc định Full: 59 tool)

Chạy thật trên Linux — `system_info` (`/proc/cpuinfo`/`/proc/meminfo`/
`df`/`ps`/`lspci`), `list_processes` (`ps`), `list_windows` +
`focus_window`/`wait_for_window`/`close_window`/`set_window_state`
(`wmctrl`, fallback `xdotool`), `screenshot`/`screen_preview`/
`get_pixel_color`/`find_color_on_screen`/`count_color_on_screen`/
`wait_for_pixel`/`snapshot` (gnome-screenshot/scrot/grim/`import` +
giải mã PNG thuần Python), `mouse_move`/`mouse_click`/`mouse_drag`/
`mouse_path`/`mouse_scroll`/`scroll_at`/`keyboard_type`/
`keyboard_hotkey`/`send_keys` (`xdotool`, fallback `pyautogui`),
`clipboard_get_text`/`clipboard_set_text` (`xclip`/`xsel`/`wl-copy`),
`list_directory`/`read_text_file`/`write_text_file`/`search_files`/
`stat_file`/`copy_file`/`move_file`/`delete_file` (Python thuần),
`launch_application`/`open_path`/`activate_or_launch` (`xdg-open`,
`gtk-launch`), `run_command` (shell `bash` mặc định), `terminate_process`/
`kill_process`, `notify_on_screen` (`notify-send`), `user_list`
(`getent passwd` + nhóm sudo), `ui_tree`/`ui_find` (chỉ đọc, qua
`xwininfo` — X11), `find_text_on_screen`/`read_window_text` (OCR —
**cần cài tesseract**: `sudo apt install tesseract-ocr`),
`set_display_resolution` (`xrandr`, X11), `run_workflow`/`save_workflow`/
`list_workflows`/`run_saved_workflow`/`delete_workflow`,
`input_sequence`, `mango_status`, `control_status`, `lock_status`,
`control_login`/`control_logout`, `auto_logon_status` (chỉ đọc).
`tunnel_info` không nằm trong scope mặc định (Shell Tunnel đã gỡ,
như bản macOS).

Stub rõ ràng (trả `PLATFORM_UNSUPPORTED`, không crash) — mở dashboard
đặt scope gọi các tool này sẽ nhận lỗi có hướng dẫn thay thế:

- `desktop_*` (21 tool): cần `agent-desktop.exe`, chỉ có trên Windows.
- `registry_get`/`registry_set`: chỉ có trên Windows (Linux dùng
  `gsettings`, gọi qua `run_command`).
- `powershell`: chỉ có trên Windows (dùng `run_command` shell `bash`;
  nếu đã cài `pwsh` thì `run_command` với `shell='powershell'`).
- `ui_click`/`ui_set_text`/`ui_get_text`/`find_controls`/`click_control`/
  `set_control_text`/`get_control_text`/`click_label`/`multi_click`:
  UI Automation sâu cần API Accessibility native (chưa có); dùng
  `ui_find` + `mouse_click` theo tọa độ thay thế.
- `set_busy_overlay`: MangoOverlay.exe chỉ có trên Windows.
- `auto_logon_enable`/`auto_logon_disable`/`user_add`/`user_remove`/
  `user_set_default`/`switch_user`/`config_set_user_password`: quản trị
  tài khoản/mật khẩu Linux cần root + làm tay (Settings / `useradd`).
  `auto_logon_status` đọc được qua `/etc/gdm3/custom.conf` (chỉ đọc).

## Secret lưu ở đâu (bảo mật)

- `machine_secret` **không** nằm plaintext trong `server-client.json`:
  client ghi secret vào **Secret Service** của user
  (gnome-keyring / KWallet, service `com.mango.client`, account
  `machine_secret`, qua lệnh `secret-tool`); trong file JSON chỉ còn
  con trỏ `secret-service:com.mango.client:machine_secret`. Secret
  được truyền cho `secret-tool` qua **stdin** (không lộ qua `ps`).
- Secret Service không dùng được (chưa cài gnome-keyring, chạy qua
  SSH không có D-Bus, chưa có `secret-tool`): client tự rơi về lưu
  plaintext trong JSON **kèm cảnh báo rõ trong log** — file config
  được `chmod 600` (chỉ user đọc được). Vẫn chạy được, chỉ kém an
  toàn hơn. Cài `sudo apt install gnome-keyring libsecret-tools`,
  đăng nhập lại để keyring mở khóa rồi enroll lại để quay về
  Secret Service.
- Đổi user chạy client hoặc copy file config sang máy Linux khác thì
  con trỏ Secret Service vô dụng — phải enroll lại (lấy secret mới).
  Đó là hành vi đúng (secret bị lấy trộm cũng không dùng được ở máy khác).
- Không bao giờ gửi mật khẩu Linux / mật khẩu user lên Server. Client
  không hỏi mật khẩu, không hiện hộp thoại khi áp dụng scope/upgrade/
  restart — tự áp dụng và ghi log tại chỗ.

## Xử lý sự cố

| Triệu chứng | Cách xử lý |
|---|---|
| Log `Dang cho quan tri vien duyet may tren dashboard (pending approval)` | Bình thường với máy mới: vào dashboard duyệt máy pending; client vẫn chạy và tự nối, duyệt xong nhận lệnh ngay, không cần mã/khởi động lại |
| `XAC THUC THAT BAI (BAD_MACHINE_CREDENTIAL)` | Máy chưa được duyệt / secret bị thu hồi — duyệt máy trên dashboard rồi đợi client tự nối lại (backoff, không cần khởi động lại) |
| `Khong noi duoc Server` | Kiểm tra mạng + URL Server trong config; `curl -I https://host:8443` |
| `SSL: CERTIFICATE_VERIFY_FAILED` | Cài `certifi` (`python3 -m pip install --user certifi`) rồi chạy lại; client tự trỏ `SSL_CERT_FILE` về certifi nếu có |
| Chuột/phím/cửa sổ không có tác dụng | Cài `xdotool` + `wmctrl`; kiểm tra đang ở phiên X11 (`echo $XDG_SESSION_TYPE` — phải ra `x11`, nếu ra `wayland` thì đăng nhập lại bằng "Ubuntu on Xorg") |
| `screenshot` lỗi | Cài 1 công cụ chụp màn hình (`gnome-screenshot` cho X11, `grim` cho Wayland) |
| `Secret Service ... that bai` trong log | Cài `gnome-keyring` + `libsecret-tools`, đăng nhập lại để keyring mở khóa; nếu chạy qua SSH thì dùng plaintext fallback (đã có cảnh báo, file config quyền 600) |
| Client chạy rồi tắt ngay | Xem `~/.local/share/MangoClient/logs/client.log`; thử chạy tay `python3 ~/.local/share/MangoClient/run_client.py` để thấy lỗi trực tiếp |
| Service không chạy | `systemctl --user status mango-client.service`; `journalctl --user -u mango-client.service -n 50` |
| Nâng cấp xong client không chạy lại | `systemctl --user restart mango-client.service`; kiểm tra log |

## Cấu trúc gói

```text
MangoClient-2.2.3-linux.zip        (flat — không có thư mục gốc, giống gói Windows/Mac,
                                     để đường nâng cấp tự động copy đè đúng chỗ)
├── install.sh                     (cài đặt, +x)
├── uninstall.sh                   (gỡ cài đặt, +x)
├── mango-client.service           (mẫu systemd user service, install.sh ghi đè bằng bản thật)
├── README-linux.md                (file này)
├── CHANGELOG.md                   (lịch sử bản Linux)
├── server-client.example.json     (mẫu config — host để trống, không có host thật)
├── run_client.py                  (điểm chạy chính)
├── mangoclient/
│   ├── __init__.py                (VERSION = "2.2.3")
│   ├── agent.py                   (WebSocket/heartbeat/upgrade/xoay secret — như Windows,
│   │                               chỉ khác migrate secret sang Secret Service;
│   │                               + tự sửa lỗi 2.2.2: watchdog, dispatch nền,
│   │                               fallback, file heartbeat)
│   ├── selfheal.py                (Watchdog + HeartbeatFile + load_settings, stdlib only)
│   ├── config.py                  (config + scope mặc định Linux 59 tool + selfheal)
│   ├── ed25519_verify.py          (verify chữ ký Ed25519, y hệt bản Windows/Mac)
│   └── updater.py                 (updater Linux: cp -R + systemctl --user restart)
├── tests/
│   ├── test_selfheal_linux.py     (24 test tự sửa lỗi, port từ test_selfheal_mac.py)
│   └── test_client_linux.py       (test hồi quy: version/config/Secret Service/
│                                    Ed25519/PNG/updater/system_info + user_list thật)
└── mangoengine/
    ├── __init__.py
    ├── errors.py                  (MangoError, y hệt bản Windows/Mac)
    ├── secretstore.py             (lưu secret trong Secret Service qua `secret-tool`)
    ├── config.py                  (cấu hình engine rút gọn cho Linux)
    ├── core.py                    (toàn bộ tool Linux + stub Windows/macOS-only)
    ├── server_tools.py            (control_*, user_list qua getent, stub còn lại)
    └── direct_engine.py           (dispatch tool trong process)
```

## Khác biệt với bản Windows 2.2.1 / macOS 2.2.2 (tóm tắt)

- Secret: Secret Service (`secret-tool`, stdin) thay vì DPAPI / Keychain;
  fallback plaintext trong file config quyền 600 (cả hai bản kia cũng
  có fallback tương tự).
- Engine: lệnh Linux thay vì Win32/WMI/registry/Scheduled Task hay
  lệnh macOS; không có `agent-desktop.exe`, `gui_agent.py`,
  `local_mcp.py`, `backend.py`/`session.py`/`lock.py`/`overlay.py`/
  `uia.py`/`autologon.py`/`users.py` (đều là khái niệm Windows).
- Cài đặt: `install.sh` + systemd user service thay vì installer `.exe`
  + Scheduled Task hay launchd; không cần quyền Admin/sudo.
- Config: `~/.config/MangoClient/server-client.json` thay vì
  `C:\MangoClient\server-client.json` hay
  `~/Library/Application Support/MangoClient/server-client.json`.
- Shell mặc định của `run_command`: `bash` thay vì `powershell`/`zsh`.
- `screen_preview`/`snapshot` trả PNG (không có PIL trên Linux chuẩn),
  `snapshot` thu nhỏ bằng giải mã PNG thuần Python.
