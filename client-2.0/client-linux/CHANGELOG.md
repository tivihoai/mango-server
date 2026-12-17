## 2.3.1 — 2026-12-17: fix Linux upgrade crash loop

- Updater chạy qua `systemd-run --user` để thoát khỏi cgroup của `mango-client.service` (trước đây client thoát code 0, systemd giết updater con trong cùng cgroup trước khi copy/restart, máy offline tới reboot rồi lặp lại).
- Script updater ghi log, backup bản cũ, rollback nếu service không lên, unit thêm `KillMode=process`.

# CHANGELOG — Mango Client Linux


## 2.3.0 — 2026-12-17: Assist (background/guide/dry-run/stream/instant/batch/safety/latency, khong voice)

- 13 tool Assist moi; scope mac dinh tang tuong ung. Gioi han nen
  tang ghi ro trong assist_status/README.
## 2.2.3 — 2026-12-16: enroll khong can ma (codeless), cho duyet tren dashboard

- May moi tu enroll khong can ma dang ky: `run_client.py` khong con
  dung/bao loi khi thieu ma, `agent.enroll()` khong con bat buoc
  token va khong gui `enrollment_token` khi khong co ma. May moi
  vao trang thai pending; client ghi log cho duyet (pending
  approval) va van chay/cho, duyet tren dashboard la nhan lenh ngay.
- `--enroll-token` / `MANGO_ENROLL_TOKEN` van giu lam tuy chon truyen
  qua cho Server cu con bat ma (ke ca field `enrollment_token` trong
  config do installer ghi khi nguoi cai truyen ma).
- Cai lai tren may da co identity (machine_id + secret) thi giu
  nguyen identity, khong enroll lai; `enrollment_token` cu con sot
  bi xoa sau khi enroll xong va khi cai lai khong truyen ma.
- `install.sh` khong con huong dan lay/nhap ma dang ky; buoc tiep
  theo chi con duyet may pending tren dashboard.

## 2.2.2 — 2026-12-03: ban Linux dau tien (Ubuntu)

Ban Linux dau tien, theo mau client macOS 2.2.2. Cung giao thuc voi
ban Windows 2.2.1 (enroll bang ma dang ky, WSS + machine_id/secret,
heartbeat 30s, scope theo may, tu xoay secret 90 ngay, nang cap verify
chu ky Ed25519). Chi thay doi trong cay `client-2.0/client-linux/`
(khong dung file Windows/Mac, khong dung server).

### Tang may Linux (khac Windows/macOS)

- **Secret** (`mangoengine/secretstore.py` moi): luu trong Secret
  Service qua lenh `secret-tool` (gnome-keyring / KWallet), con tro
  `"secret-service:com.mango.client:machine_secret"` trong JSON.
  Secret truyen qua stdin (khong lo qua `ps` nhu lenh `security -w`
  tren macOS). Khong co Secret Service (`secret-tool` / D-Bus /
  keyring) thi fallback plaintext trong `server-client.json` quyen
  600 kem canh bao ro rang — van chay duoc, chi kem an toan hon.
  Migrate secret plaintext cu sang Secret Service khi chay lan dau.
- **Engine** (`mangoengine/core.py`): lenh Linux thay vi Win32/macOS.
  `system_info` (/proc/cpuinfo, /proc/meminfo, df, ps, lspci),
  `list_processes` (ps), `list_windows`/`focus_window`/
  `wait_for_window`/`close_window`/`set_window_state` (wmctrl, fallback
  xdotool), `screenshot`/`screen_preview`/`get_pixel_color`/
  `find_color_on_screen`/`count_color_on_screen`/`wait_for_pixel`/
  `snapshot` (gnome-screenshot/scrot/grim/`import` + giai ma PNG thuan
  Python, tai dung code Mac), `mouse_*`/`keyboard_*`/`send_keys`/
  `scroll_at` (xdotool, fallback pyautogui), clipboard (xclip/xsel/
  wl-copy), `launch_application`/`open_path`/`activate_or_launch`
  (xdg-open, gtk-launch), `run_command` (shell `bash` mac dinh),
  `notify_on_screen` (notify-send), `user_list` (getent passwd +
  nhom sudo), `ui_tree`/`ui_find` (xwininfo, X11), OCR bang tesseract
  neu da cai, `set_display_resolution` (xrandr), file tools + workflows
  + input_sequence (tai dung code Mac).
- **Scope mac dinh 40 tool** (23 read + 17 control), giong het ban
  Mac: chi tool Linux that su chay duoc; `desktop_*`, registry,
  powershell, UI Automation sau, quan tri user/password la stub
  PLATFORM_UNSUPPORTED ro rang.
- **Cai dat** (`install.sh` + `mango-client.service`): khong sudo,
  code o `~/.local/share/MangoClient`, config o
  `~/.config/MangoClient/server-client.json` (chmod 600), systemd user
  service `mango-client.service` (Restart=on-failure). `uninstall.sh`
  xoa service + code + config + secret Secret Service.
- **Nang cap** (`mangoclient/updater.py`): cp -R + khoi dong lai bang
  `systemctl --user restart mango-client.service` (fallback chay truc
  tiep neu khong co service).
- **Config** (`mangoclient/config.py`): `save()` chmod 600 file config;
  scope mac dinh 40 tool; `selfheal` + `server_fallback_urls` nhu ban Mac.

### Tu sua loi (self-heal, 2.2.2 — co ngay tu ban Linux dau tien)

Port tu co che tu sua loi cua client Windows trong MangoMCP 0.15.0
(giong ban Mac 2.2.2, khong phai port rieng sau nay):

- **Watchdog** (`mangoclient/selfheal.py` moi + `agent.py`): qua
  `no_ack_seconds` = 90s khong co message nao tu Server (ke ca
  `heartbeat_ack`) thi ep dong WebSocket de noi lai ngay; ping
  `ping_interval=20` / `ping_timeout=20`.
- **Background call dispatch** (`agent.py`): message `call` dispatch
  sang tac vu rieng — 1 tool treo khong bao gio ket vong doc message nua.
- **Timeout goi tool local** (`agent.py`): `execute_call` dung
  `call_timeout_seconds` (mac dinh 60s); qua timeout tra `LOCAL_CALL_TIMEOUT`.
- **Thu khoi dong lai engine local** (`agent.py`): goi tool local loi
  3 lan lien tiep thi goi `local.initialize()` (best-effort).
  Tren Linux engine chay trong cung process (DirectEngine) nen
  `initialize()` la no-op — buoc nay chi la thu lai nhe, khong co
  engine rieng de khoi dong lai (xem muc "Khong ap dung" ben duoi).
- **Retry backoff + fallback + ALERT** (`agent.py`, `config.py`):
  backoff 5s -> 10s -> 30s -> 60s; sau 3 lan that bai lien tiep thi
  thu tung URL trong `server_fallback_urls`; sau 5 lan thi ghi
  `TU SUA ALERT` nhung VAN thu lai mai (khong tu thoat).
  `server_fallback_urls` mac dinh RONG — khong co server du phong,
  chi retry endpoint chinh (quyet dinh cua sep Jun).
- **File heartbeat** (`mangoclient/selfheal.py`, `agent.py`):
  ghi `client-heartbeat.json` canh file config moi `check_seconds` =
  5s (loop_ts / server_ts / fail_count / url), ghi kieu atomic
  (tmp + os.replace). Tren Linux file nay chi de chan doan (xem muc
  "Khong ap dung").
- **Lam moi trang thai local dinh ky** (`agent.py`): `_status_refresh_loop`
  goi `refresh_local_status` moi 60s trong thread rieng, khong chay
  dong bo trong WS handler.
- **UTF-8 `errors="replace"`** cho moi `subprocess.run(text=True)`:
  `mangoengine/core.py` (`_run`, `run_command`) va
  `mangoengine/secretstore.py` (`_run_secret_tool`).
- **Test**: `tests/test_selfheal_linux.py` (24 test, port tu
  test_selfheal_mac.py) + `tests/test_client_linux.py` (test hoi quy:
  version, config/scope 40 tool, Secret Service fallback, Ed25519,
  PNG, updater, DirectEngine, .sh, run_client --help, install.sh
  end-to-end voi systemd gia lap, system_info/user_list/run_command
  that tren Linux). Xem README-linux.md.

### KHONG ap dung tren Linux (va vi sao)

- **Supervisor Windows** (`supervisor.py`, `supervisor.json`): Linux
  khong co supervisor. systemd user service (`mango-client.service`,
  Restart=on-failure) chi khoi dong lai client khi process chet/crash
  — khong doc file heartbeat, khong phat hien vong lap ket (loop_ts cu)
  hay client khong noi duoc Server (server_ts cu). File heartbeat tren
  Linux vi vay chi de chan doan bang tay, khong co ben nao tu dong
  hanh dong dua tren no. Day la gioi han that cua ban Linux 2.2.2
  (ghi ro de khong ai tuong systemd lam viec cua supervisor).
- **IPC engine local 8766/8767 + `LocalMcpClient`**: Linux khong co
  engine rieng / MCP loopback — engine chay trong cung process qua
  `DirectEngine`. Nen khong co sua IPC flap, khong co
  `find_active_session()` / GUI agent / RDP — cac phan do la chuyen
  cua Windows, khong ton tai tren Linux.
- **`_reinit_local_engine` chi la no-op**: vi ly do tren,
  `DirectEngine.initialize()` khong khoi dong lai cai gi ca. Leo
  thang that su tren Linux la: watchdog noi lai WS, roi systemd khoi
  dong lai ca process neu no crash.
- **Scheduled Task / launchd**: Linux dung systemd user service.
- **`server_fallback_urls` rong**: theo quyet dinh cua sep Jun (khong
  co server du phong). Co che fallback van co trong code — chi can
  dien URL vao config la dung duoc, khong can doi code.
- **Wayland**: chuot/ban phim/cua so (xdotool/wmctrl/xwininfo) chi lam
  viec day du tren phien X11; tren Wayland, xdotool chi dieu khien
  duoc app XWayland, wmctrl/xwininfo khong thay cua so Wayland native.
  Chup man hinh tren Wayland dung `grim` (wlroots); GNOME Wayland can
  portal (gnome-screenshot khong chup duoc toan man hinh). Xem
  README-linux.md muc "X11 hay Wayland?".

### Van chua test tren may Ubuntu that

Nhu ban Mac 2.2.1/2.2.2: xdotool / wmctrl / chup man hinh / Secret
Service / systemd user service that chua chay thu tren Ubuntu desktop
that — chi kiem chung logic tren may Linux dev (py_compile, unit test,
`sh -n`, `run_client.py --help`, install.sh voi systemd gia lap,
system_info/user_list/run_command that tren Linux).
