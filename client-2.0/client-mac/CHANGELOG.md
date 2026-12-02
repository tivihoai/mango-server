# CHANGELOG — Mango Client macOS

## 2.2.2 — 2026-12-03: tu sua loi (self-heal), port tu MangoMCP 0.15.0

Port co che tu sua loi cua client Windows trong MangoMCP 0.15.0 sang
client Mac. Chi thay doi trong cay `client-2.0/client-mac/` (khong
dung file Windows, khong dung server).

### Da port (hoat dong tren Mac)

- **Watchdog** (`mangoclient/selfheal.py` moi + `agent.py`): qua
  `no_ack_seconds` = 90s khong co message nao tu Server (ke ca
  `heartbeat_ack`) thi ep dong WebSocket de noi lai ngay; ping
  `ping_interval=20` / `ping_timeout=20` de thu vien WS tu phat hien
  ket noi chet nua duong.
- **Background call dispatch** (`agent.py`): message `call` dispatch
  sang tac vu rieng (`_handle_call_message`) — 1 tool treo khong bao
  gio ket vong doc message nua; cac message khac (heartbeat_ack,
  upgrade, admin) van xu ly binh thuong.
- **Timeout goi tool local** (`agent.py`): `execute_call` gio dung
  `call_timeout_seconds` (mac dinh 60s — truoc day field nay co nhung
  khong ai dung); qua timeout tra `LOCAL_CALL_TIMEOUT`.
- **Thu khoi dong lai engine local** (`agent.py`): goi tool local loi
  3 lan lien tiep thi goi `local.initialize()` (best-effort).
  Tren Mac engine chay trong cung process (DirectEngine) nen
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
  (tmp + os.replace). Tren Mac file nay chi de chan doan (xem muc
  "Khong ap dung").
- **Lam moi trang thai local dinh ky** (`agent.py`): `_status_refresh_loop`
  goi `refresh_local_status` moi 60s trong thread rieng, khong chay
  dong bo trong WS handler.
- **UTF-8 `errors="replace"`** cho moi `subprocess.run(text=True)`:
  `mangoengine/core.py` (`_run`, `run_command`) va
  `mangoengine/keychain.py` (`_run_security`) — cung ho loi cp1252
  tung lam chet reader thread / treo lenh tren ban Windows.
- **Cau hinh moi** (`config.py`): `DEFAULT_CONFIG` them `"selfheal":
  {}` + `"server_fallback_urls": []`; method `ws_url_candidates()`
  (URL chinh + du phong hop le, bo qua URL sai dinh dang).
- **Test**: `tests/test_selfheal_mac.py` (24 test: load_settings,
  Watchdog, HeartbeatFile, URL candidates, ServerLink — timeout,
  re-init sau 3 loi, dispatch nen) + `tests/test_client_mac.py`
  (23 test hoi quy: version, config/scope 40 tool, Keychain fallback,
  Ed25519, PNG, updater, DirectEngine, .sh, run_client --help).
  Ca 47 test pass local (Linux + venv websockets/cryptography).
  Bo kiem chung ad-hoc cua 2.2.1 (58 test, khong luu thanh file)
  duoc viet lai thanh `tests/test_client_mac.py` de chay lai duoc
  bang 1 lenh.

### KHONG ap dung tren Mac (va vi sao)

- **Supervisor Windows** (`supervisor.py`, `supervisor.json`): Mac
  khong co supervisor. launchd (`com.mango.client`, KeepAlive) chi
  khoi dong lai client khi process chet/crash — khong doc file
  heartbeat, khong phat hien vong lap ket (loop_ts cu) hay client
  khong noi duoc Server (server_ts cu). File heartbeat tren Mac vi
  vay chi de chan doan bang tay, khong co ben nao tu dong hanh dong
  dua tren no. Day la gioi han that cua ban Mac 2.2.2 (ghi ro de
  khong ai tuong launchd lam viec cua supervisor).
- **IPC engine local 8766/8767 + `LocalMcpClient`**: Mac khong co
  engine rieng / MCP loopback — engine chay trong cung process qua
  `DirectEngine`. Nen khong co sua IPC flap, khong co
  `find_active_session()` / GUI agent / RDP — cac phan do la chuyen
  cua Windows, khong ton tai tren macOS.
- **`_reinit_local_engine` chi la no-op**: vi ly do tren,
  `DirectEngine.initialize()` khong khoi dong lai cai gi ca. Leo
  thang that su tren Mac la: watchdog noi lai WS, roi launchd khoi
  dong lai ca process neu no crash.
- **Scheduled Task**: Mac dung launchd, khong co Scheduled Task.
- **`server_fallback_urls` rong**: theo quyet dinh cua sep Jun (khong
  co server du phong). Co che fallback van co trong code — chi can
  dien URL vao config la dung duoc, khong can doi code.

### Van chua test tren may Mac that

Nhu 2.2.1: `screencapture` / Keychain / CoreGraphics permissions /
launchd chua chay thu tren macOS that — chi kiem chung logic tren
Linux (py_compile, unit test, `sh -n`, `run_client.py --help`).

## 2.2.1 — 2026-12-01: ban macOS dau tien

Cung giao thuc voi ban Windows 2.2.1 (enroll bang ma dang ky, WSS +
machine_id/secret, heartbeat 30s, scope theo may, tu xoay secret
90 ngay, nang cap verify chu ky Ed25519). Khac biet: secret trong
Keychain macOS (thay vi DPAPI), engine bang lenh macOS, cai dat
bang launchd. Scope mac dinh 40 tool (23 read + 17 control).
Chua test tren may Mac that.
