# Mango Client macOS 2.2.4

Client macOS cho Mango Server — cùng giao thức với bản Windows 2.2.1
(enroll không cần mã — máy mới chờ duyệt trên dashboard;
mã đăng ký chỉ là tùy chọn cho Server cũ, WebSocket WSS + xác thực machine_id/secret,
heartbeat 30s, scope theo máy, tự xoay secret 90 ngày, nâng cấp có
verify chữ ký Ed25519), chỉ khác tầng máy: secret lưu trong Keychain,
engine chạy bằng lệnh macOS, cài đặt bằng launchd.

> **CHƯA ĐƯỢC TEST TRÊN MÁY MAC THẬT.** Bản này được kiểm chứng trên
> Linux/Windows bằng: `py_compile` toàn bộ file Python, test logic
> thuần Python (PNG decode, Ed25519, config, dispatch, updater script),
> kiểm tra cú pháp `install.sh`/`uninstall.sh` và plist XML. Các lệnh
> macOS (`screencapture`, `security`, CoreGraphics qua ctypes,
> `osascript`, launchd) chưa chạy thử trên macOS thật — cài xong hãy
> làm theo mục "Kiểm tra sau khi cài" bên dưới và báo lỗi nếu gặp.

## Yêu cầu

- macOS 12+ (Monterey trở lên; khuyên macOS 13+).
- Python 3.10+ (`python3 --version`). Có sẵn trên macOS 12.3+;
  nếu chưa có: cài từ [python.org](https://www.python.org/downloads/macos/)
  hoặc `brew install python`.
- Mạng tới được Mango Server (URL + port, xem dashboard).
- **Không cần mã đăng ký**: client tự enroll, máy mới ở trạng thái
  pending chờ quản trị viên duyệt trên dashboard. Chỉ khi nối
  Server cũ còn bắt mã mới cần `--enroll-token <ma>` (hoặc biến
  môi trường `MANGO_ENROLL_TOKEN`).
- Quyền cài: **không cần sudo** — mọi thứ nằm trong thư mục của user.

## Cài đặt (khuyên dùng)

```sh
# 1. Giải nén MangoClient-2.2.4-macOS.zip, vào thư mục vừa giải nén.
# 2. Chạy install.sh (thay URL Server thật; KHÔNG cần mã đăng ký):
sh install.sh --server-url https://your-server.example.com:8443
# Server cũ còn bắt mã thì thêm: --enroll-token <ma-dang-ky>
```

Script sẽ:

1. Kiểm tra macOS + Python 3.10+, cài `websockets` + `certifi` nếu thiếu
   (`python3 -m pip install --user ...`).
2. Chép code vào `~/Applications/MangoClient` (đổi bằng `--install-dir`).
3. Tạo/cập nhật `~/Library/Application Support/MangoClient/server-client.json`
   (ghi Server URL; **giữ lại** file cũ nếu đã có — cài lại trên máy
   đã enroll thì giữ nguyên machine_id/secret, không enroll lại,
   và xóa `enrollment_token` cũ còn sót).
4. Đăng ký launchd `com.mango.client` (chạy lúc đăng nhập, tự chạy lại
   khi crash) và chạy client ngay.

Sau đó:

```sh
# Xem log (client ghi ra đây khi chạy bằng launchd):
tail -f ~/Library/Logs/MangoClient/client.log
```

## Cài đặt bằng tay (không dùng install.sh)

```sh
# 1. Cài phụ thuộc:
python3 -m pip install --user websockets certifi

# 2. Chép code:
mkdir -p ~/Applications/MangoClient
cp -R mangoclient mangoengine run_client.py ~/Applications/MangoClient/

# 3. Tạo config từ mẫu rồi sửa server_host:
mkdir -p ~/Library/Application\ Support/MangoClient
cp server-client.example.json ~/Library/Application\ Support/MangoClient/server-client.json
# Sửa "server_host": "your-server.example.com" thành host thật, giữ use_tls=true.
chmod 600 ~/Library/Application\ Support/MangoClient/server-client.json

# 4. Enroll lần đầu (KHÔNG cần mã đăng ký — cứ chạy):
python3 ~/Applications/MangoClient/run_client.py
# Client tự enroll không cần mã, ghi log chờ duyệt; máy mới ở trạng
# thái pending — quản trị viên duyệt trên dashboard thì máy mới
# nhận lệnh được. Server cũ còn bắt mã: thêm --enroll-token <ma>.

# 5. Đăng ký chạy lúc đăng nhập (launchd) — tạo file
#    ~/Library/LaunchAgents/com.mango.client.plist với nội dung mẫu dưới đây
#    (thay <python3> bằng đường dẫn `which python3`, <home> bằng $HOME):
```

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key>
	<string>com.mango.client</string>
	<key>ProgramArguments</key>
	<array>
		<string>/usr/bin/python3</string>
		<string>/Users/&lt;ten-user&gt;/Applications/MangoClient/run_client.py</string>
		<string>--config</string>
		<string>/Users/&lt;ten-user&gt;/Library/Application Support/MangoClient/server-client.json</string>
	</array>
	<key>RunAtLoad</key>
	<true/>
	<key>KeepAlive</key>
	<true/>
	<key>StandardOutPath</key>
	<string>/Users/&lt;ten-user&gt;/Library/Logs/MangoClient/client.log</string>
	<key>StandardErrorPath</key>
	<string>/Users/&lt;ten-user&gt;/Library/Logs/MangoClient/client.log</string>
</dict>
</plist>
```

```sh
launchctl load ~/Library/LaunchAgents/com.mango.client.plist
launchctl list com.mango.client   # kiểm tra job đang chạy
```

## Quyền macOS sẽ hỏi (cấp 1 lần)

| Quyền | Để làm gì | Cấp ở đâu |
|---|---|---|
| **Accessibility** | Chuột/bàn phím (CoreGraphics) — bắt buộc cho mọi tool điều khiển | System Settings → Privacy & Security → Accessibility → thêm Python (`/usr/bin/python3` hoặc Python đã cài) rồi bật |
| **Screen Recording** | Chụp màn hình, đọc pixel, OCR | System Settings → Privacy & Security → Screen Recording → thêm Python rồi bật |
| **Keychain** | Lần đầu client lưu/đọc secret, macOS hỏi "security wants to use your confidential information…" | Bấm **Always Allow** để client chạy không cần người ngồi máy |
| Automation (System Events) | Liệt kê/điều khiển cửa sổ qua AppleScript | macOS hỏi lần đầu, bấm OK |

Chưa cấp quyền thì tool trả lỗi rõ ràng (không crash client):
chuột/phím không có tác dụng nếu thiếu Accessibility; `screenshot`
lỗi `SCREENSHOT_FAILED` nếu thiếu Screen Recording.

## Kiểm tra sau khi cài (trên máy Mac thật)

```sh
# 1. Client đang chạy + nối Server:
tail -20 ~/Library/Logs/MangoClient/client.log
#    Phải thấy "Da noi Server." (và "Enroll xong" nếu vừa enroll).
launchctl list com.mango.client

# 2. Dashboard: máy hiện online, đúng tên, đúng bản 2.2.4.

# 3. Thử vài tool từ dashboard / Server (theo scope mặc định 86 tool):
#    - system_info, list_processes, list_windows, screenshot
#    - mouse_move / keyboard_type (sau khi cấp Accessibility)
#    - clipboard_get_text / clipboard_set_text
```

## Cập nhật lên bản mới

- **Tự động (khuyên dùng):** quản trị viên upload gói macOS mới lên
  dashboard rồi ra lệnh nâng cấp — client tự tải zip, kiểm SHA-256 +
  chữ ký Ed25519, copy đè code, chạy lại qua launchd
  (`launchctl kickstart`). Không cần làm gì trên máy Mac.
- **Bằng tay:** giải nén gói mới, chạy lại `install.sh` (giữ nguyên
  config cũ), hoặc chép đè code vào `~/Applications/MangoClient` rồi
  `launchctl kickstart -k gui/$(id -u)/com.mango.client`.

## Mo rong tool 2.2.3 (86 tool)

Tu 2.2.3, scope mac dinh co 86 tool, gan bang
Windows (100 tool). Nhom moi:

- `run_command` (zsh mac dinh), ghi/xoa file, kill_process.
- Bo `desktop_*` (21 tool): tim/click/go/chon/cuon/chu so theo nhan
  (label) - `desktop_snapshot` gan nhan 1..N cho phan tu, cac lenh
  khac dung nhan do. Xem `mangoengine/desktop_mac.py`.
- `ui_click`, `ui_set_text`, `ui_get_text`, `find_controls`: qua
  Accessibility (can quyen Accessibility cho Python).
- `registry_get` / `registry_set`: anh xa sang `defaults`
  (path = domain, vd `com.apple.dock`; name = key; reg_type SZ ->
  -string, DWORD -> -int).
- `set_display_resolution`: can `brew install displayplacer`.

Config cu (2.2.2) tu dong mo rong scope khi len 2.2.3; dashboard van
thu hep duoc bang desired_scope.

## Tự sửa lỗi (self-heal, 2.2.2 — port từ MangoMCP 0.15.0)

- **Watchdog:** quá 90s không có message nào từ Server (kể cả
  `heartbeat_ack`) thì client tự ép đóng WebSocket để nối lại; ping
  20s/20s. Log bắt đầu bằng `TU SUA:`.
- **Tool treo không kẹt vòng đọc:** message `call` chạy trong tác vụ
  riêng; gọi tool local có timeout 60s (`call_timeout_seconds`).
  Lỗi local 3 lần liên tiếp thì client thử khởi động lại engine
  local (trên Mac engine chạy trong cùng process nên bước này là
  no-op — xem CHANGELOG.md).
- **Nối lại:** backoff 5s → 10s → 30s → 60s; sau 3 lần thất bại liên
  tiếp thì thử từng URL trong `server_fallback_urls` (mặc định rỗng
  — không có server dự phòng, chỉ retry endpoint chính); sau 5 lần
  thì ghi `TU SUA ALERT` nhưng vẫn thử lại mãi, không tự thoát.
- **File heartbeat:** `client-heartbeat.json` nằm cạnh
  `server-client.json`, ghi mới mỗi 5s. Trên Mac **không có
  supervisor** đọc file này — launchd chỉ khởi động lại client khi
  process crash. File chỉ để chẩn đoán bằng tay (xem CHANGELOG.md
  mục "KHÔNG áp dụng").
- Đổi ngưỡng: sửa mục `"selfheal"` trong `server-client.json`
  (`no_ack_seconds`, `check_seconds`, `max_failures_before_fallback`,
  `max_failures_before_escalate`) rồi chạy lại client.

## Gỡ cài đặt

```sh
sh uninstall.sh            # hỏi xác nhận trước khi xóa
sh uninstall.sh --force    # xóa ngay
```

Xóa: job launchd, code, config, secret trong Keychain, log. Không xóa
Python hay `websockets`/`certifi`. **Nhớ xóa máy trên dashboard nữa.**

## Tool nào chạy được, tool nào chưa (scope mặc định: 40 tool)

Chạy thật trên macOS — `system_info` (`sw_vers`/`sysctl`/`vm_stat`/`df`/
`system_profiler`), `list_processes` (`ps`), `list_windows` +
`focus_window`/`wait_for_window`/`close_window`/`set_window_state`
(AppleScript), `screenshot`/`screen_preview`/`get_pixel_color`/
`find_color_on_screen`/`count_color_on_screen`/`wait_for_pixel`/
`snapshot` (`screencapture` + giải mã PNG thuần Python), `mouse_move`/
`mouse_click`/`mouse_drag`/`mouse_path`/`mouse_scroll`/`scroll_at`/
`keyboard_type`/`keyboard_hotkey`/`send_keys` (CoreGraphics qua ctypes),
`clipboard_get_text`/`clipboard_set_text` (`pbpaste`/`pbcopy`),
`list_directory`/`read_text_file`/`write_text_file`/`search_files`/
`stat_file`/`copy_file`/`move_file`/`delete_file` (Python thuần),
`launch_application`/`open_path`/`activate_or_launch` (`open -a`),
`run_command` (shell `zsh` mặc định), `terminate_process`/
`kill_process`, `notify_on_screen` (`display notification`),
`user_list` (`dscl`), `ui_tree`/`ui_find` (chỉ đọc, qua System Events),
`find_text_on_screen`/`read_window_text` (OCR — **cần cài tesseract**:
`brew install tesseract`), `run_workflow`/`save_workflow`/
`list_workflows`/`run_saved_workflow`/`delete_workflow`,
`input_sequence`, `mango_status`, `control_status`, `lock_status`,
`tunnel_info` (báo Shell Tunnel đã gỡ, như bản Windows).

Stub rõ ràng (trả `PLATFORM_UNSUPPORTED`, không crash) — mở dashboard
đặt scope gọi các tool này sẽ nhận lỗi có hướng dẫn thay thế:

- `desktop_*` (21 tool): cần `agent-desktop.exe`, chỉ có trên Windows.
- `registry_get`/`registry_set`: chỉ có trên Windows (macOS dùng
  `defaults`, gọi qua `run_command`).
- `powershell`: chỉ có trên Windows (dùng `run_command` shell `zsh`/`bash`;
  nếu đã cài `pwsh` thì `run_command` với `shell='powershell'`).
- `ui_click`/`ui_set_text`/`ui_get_text`/`find_controls`/`click_control`/
  `set_control_text`/`get_control_text`/`click_label`/`multi_click`:
  UI Automation sâu cần API Accessibility native (chưa có); dùng
  `ui_find` + `mouse_click` theo tọa độ thay thế.
- `set_busy_overlay`: MangoOverlay.exe chỉ có trên Windows.
- `set_display_resolution`: cần `displayplacer` (chưa hỗ trợ).
- `auto_logon_enable`/`auto_logon_disable`/`user_add`/`user_remove`/
  `user_set_default`/`switch_user`/`config_set_user_password`: quản trị
  tài khoản/mật khẩu macOS cần root + làm tay (System Settings).
  `auto_logon_status` đọc được qua `defaults` (chỉ đọc).
- `mouse_drag`/`mouse_path` chạy được nhưng chưa đưa vào scope mặc định
  (đồng bộ với bản Windows — bật tay trên dashboard nếu cần).

## Secret lưu ở đâu (bảo mật)

- `machine_secret` **không** nằm plaintext trong `server-client.json`:
  client ghi secret vào **Keychain** của user
  (service `com.mango.client`, account `machine_secret`); trong file
  JSON chỉ còn con trỏ `keychain:com.mango.client:machine_secret`.
- Keychain không dùng được (chạy qua SSH, Keychain khóa, không có GUI):
  client tự rơi về lưu plaintext trong JSON **kèm cảnh báo rõ trong
  log** — vẫn chạy được, chỉ kém an toàn hơn. Mở khóa Keychain rồi
  chạy lại client (hoặc enroll lại) để quay về Keychain.
- Đổi user chạy client hoặc copy file config sang máy Mac khác thì con
  trỏ Keychain vô dụng — phải enroll lại (lấy secret mới). Đó là hành
  vi đúng (secret bị lấy trộm cũng không dùng được ở máy khác).
- Không bao giờ gửi mật khẩu macOS / mật khẩu user lên Server. Client
  không hỏi mật khẩu, không hiện hộp thoại khi áp dụng scope/upgrade/
  restart — tự áp dụng và ghi log tại chỗ.

## Xử lý sự cố

| Triệu chứng | Cách xử lý |
|---|---|
| Log `Dang cho quan tri vien duyet may tren dashboard (pending approval)` | Bình thường với máy mới: vào dashboard duyệt máy pending; client vẫn chạy và tự nối, duyệt xong nhận lệnh ngay, không cần mã/khởi động lại |
| `XAC THUC THAT BAI (BAD_MACHINE_CREDENTIAL)` | Máy chưa được duyệt / secret bị thu hồi — duyệt máy trên dashboard rồi đợi client tự nối lại (backoff, không cần khởi động lại) |
| `Khong noi duoc Server` | Kiểm tra mạng + URL Server trong config; `curl -I https://host:8443` |
| `SSL: CERTIFICATE_VERIFY_FAILED` | Cài `certifi` (`python3 -m pip install --user certifi`) rồi chạy lại; client tự trỏ `SSL_CERT_FILE` về certifi nếu có |
| Chuột/phím không có tác dụng | Cấp Accessibility cho Python (xem bảng quyền ở trên), rồi chạy lại client |
| `screenshot` lỗi / ảnh đen | Cấp Screen Recording cho Python, rồi chạy lại client |
| `Keychain ... that bai` trong log | Mở khóa Keychain (mở Keychain Access 1 lần), bấm Always Allow khi được hỏi; nếu chạy qua SSH thì dùng plaintext fallback (đã có cảnh báo) |
| Client chạy rồi tắt ngay | Xem `~/Library/Logs/MangoClient/client.log`; thử chạy tay `python3 ~/Applications/MangoClient/run_client.py` để thấy lỗi trực tiếp |
| Nâng cấp xong client không chạy lại | `launchctl kickstart -k gui/$(id -u)/com.mango.client`; kiểm tra log |

## Cấu trúc gói

```text
MangoClient-2.2.4-macOS.zip        (flat — không có thư mục gốc, giống gói Windows,
                                     để đường nâng cấp tự động copy đè đúng chỗ)
├── install.sh                     (cài đặt, +x)
├── uninstall.sh                   (gỡ cài đặt, +x)
├── README-macOS.md                (file này)
├── CHANGELOG.md                   (lịch sử bản macOS, gồm mục tự sửa lỗi 2.2.2)
├── server-client.example.json     (mẫu config — host để trống, không có host thật)
├── run_client.py                  (điểm chạy chính)
├── mangoclient/
│   ├── __init__.py                (VERSION = "2.2.4")
│   ├── agent.py                   (WebSocket/heartbeat/upgrade/xoay secret — như Windows,
│   │                               chỉ khác migrate secret sang Keychain;
│   │                               + tự sửa lỗi 2.2.2: watchdog, dispatch nền,
│   │                               fallback, file heartbeat)
│   ├── selfheal.py                (Watchdog + HeartbeatFile + load_settings, stdlib only)
│   ├── config.py                  (config + scope mặc định macOS 86 tool + selfheal)
│   ├── ed25519_verify.py          (verify chữ ký Ed25519, y hệt bản Windows)
│   └── updater.py                 (updater macOS: cp -R + launchctl kickstart)
├── tests/
│   ├── test_selfheal_mac.py       (24 test tự sửa lỗi, port từ test_selfheal.py Windows)
│   └── test_client_mac.py         (23 test hồi quy: version/config/Keychain/Ed25519/PNG/updater)
└── mangoengine/
    ├── __init__.py
    ├── errors.py                  (MangoError, y hệt bản Windows)
    ├── keychain.py                (lưu secret trong Keychain qua lệnh `security`)
    ├── config.py                  (cấu hình engine rút gọn cho macOS)
    ├── core.py                    (toàn bộ tool macOS + stub Windows-only)
    ├── server_tools.py            (control_*, user_list qua dscl, stub còn lại)
    └── direct_engine.py           (dispatch tool trong process)
```

## Khác biệt với bản Windows 2.2.1 (tóm tắt)

- Secret: Keychain (`security`) thay vì DPAPI.
- Engine: lệnh macOS thay vì Win32/WMI/registry/Scheduled Task;
  không có `agent-desktop.exe`, `gui_agent.py`, `local_mcp.py`,
  `backend.py`/`session.py`/`lock.py`/`overlay.py`/`uia.py`/
  `autologon.py`/`users.py` (đều là khái niệm Windows).
- Cài đặt: `install.sh` + launchd thay vì installer `.exe` +
  Scheduled Task; không cần quyền Admin/sudo.
- Config: `~/Library/Application Support/MangoClient/server-client.json`
  thay vì `C:\MangoClient\server-client.json`.
- Shell mặc định của `run_command`: `zsh` thay vì `powershell`.
- `screen_preview` trả PNG thay vì JPEG (không có PIL trên macOS chuẩn).
