# Changelog

All notable changes to Mango Server and Mango Client are documented here.
Versions follow the pair `Server x.y.z + Client a.b.c`.

## Server 1.4.3 — 2026-12-23/25 — Claude connector + Linux server

- Callback chính thức `https://claude.ai/api/mcp/auth_callback` được
  chấp nhận sẵn như redirect Gemini: OAuth client tạo tay để trống
  Redirect URI vẫn nối Claude được (vẫn bắt PKCE S256 + client secret
  với confidential client). Trước đây authorize trả 400 vì callback
  Claude chưa đăng ký, Claude báo “Couldn't reach”.
- `GET`/`DELETE /mcp` chưa xác thực trả 401 kèm discovery
  `WWW-Authenticate` (trước đây 405), `OPTIONS` trả CORS preflight;
  request discovery không token không tính vào auth rate limiter để
  IP egress dùng chung của Anthropic/Google không bị khóa oan.
- Scope `offline_access`, `iss` trong authorize response, audit
  `oauth.authorize_rejected`, trang consent hiện host đích.
- URL domain-only dùng được như `/mcp` (metadata resource khớp URL
  đã nhập); URL chuẩn vẫn là `https://<host>/mcp`.
- **Server chạy chính thức trên Linux (systemd):** bộ cài
  `server-setup/linux/` (installer, unit `mangoserver.service`,
  polkit rule cho dashboard Restart/snapshot-restore,
  start/stop/restart/uninstall script, gói
  `MangoServer-1.4.3-linux.tar.gz`), quyền dữ liệu thư mục 700 /
  file 600, snapshot ghi nhận platform và giữ mode file. Cùng định
  dạng dữ liệu với Windows nên chuyển host Windows↔Linux bằng
  snapshot, client/token/OAuth/signing key giữ nguyên, không enroll
  lại. Đã cutover production sang Debian 13 VM ngày 2026-12-25.
- Server enforce `desired_scope` ở cả MCP và dashboard
  (`TOOL_NOT_IN_SCOPE`): máy Restricted chưa áp scope xuống client
  vẫn không gọi được tool ngoài scope như `powershell`.
- `upgrade_available` gửi kèm chữ ký Ed25519 của gói đã ký.
- Client giữ nguyên: Windows 2.3.3, macOS 2.3.0, Linux 2.3.1,
  Android 1.1.9, MangoMCP engine 0.15.0.

## Windows Client 2.3.3 — 2026-12-17 — Overlay on-demand (không thường trú)

- **MangoOverlay.exe không còn thường trú:** không pill/tray/process
  khi máy idle. Chỉ spawn khi busy thủ công, notify hoặc marker
  guide/dry-run; hết trạng thái + grace 3 giây thì tự thoát. Tool
  thường (core/background/instant/stream) không cần overlay.
- **GUI agent lệch version tự khởi động lại:** agent cũ sống sót qua
  upgrade (reconnect IPC mang code cũ) bị shutdown và mở lại bản mới,
  tránh lỗi `UNKNOWN_TOOL` sau nâng cấp. Router IPC từ chối hello
  lệch version (gửi `__shutdown` cho agent cũ reconnect muộn) để hai
  GUI agent không tranh nhau một cổng IPC — lỗi thấy ở pilot 2.3.1
  nội bộ cùng ngày, bản 2.3.3 thay thế các bản pilot 2.3.1/2.3.2 nội bộ cùng ngày trước khi ra fleet.
- Updater/installer đóng MangoOverlay trước khi copy (không khóa exe);
  build fail loudly nếu thiếu source overlay on-demand.
- Server giữ **1.4.2**, macOS Client giữ **2.3.0**, Linux Client giữ
  **2.3.1**, Android giữ **1.1.9**, MangoMCP engine giữ **0.15.0**.

## Server 1.4.2 + Linux Client 2.3.1 — 2026-12-17 — Platform guard nâng cấp + sửa updater Linux

- **Platform guard (Server 1.4.2):** đặt target nâng cấp trống chọn
  gói mới nhất **đúng nền tảng** của máy (Windows/macOS/Linux theo
  hậu tố gói); gói sai nền tảng bị từ chối `PLATFORM_MISMATCH` ở cả
  dashboard, MCP `machine_upgrade` và tầng heartbeat (target cũ sai
  nền tảng tự bị hủy + ghi audit, không gửi lệnh xuống máy).
- **Integrated stack bị chặn:** máy chạy engine tích hợp 0.15.x
  ([internal machine]/[internal machine]) không nhận gói client zip qua dashboard/MCP
  (`INTEGRATED_STACK`) — nâng cấp các máy này bằng quy trình riêng,
  không qua gói client; hủy target vẫn luôn được phép. Dashboard
  hiện cảnh báo integrated stack trong chi tiết máy.
- **Linux Client 2.3.1:** updater chạy qua `systemd-run --user` để
  thoát cgroup của `mango-client.service` (trước đây client thoát
  code 0, systemd giết updater con trong cùng cgroup trước khi
  copy/restart — máy offline tới reboot rồi lặp lại); unit thêm
  `KillMode=process`; script updater ghi log, backup bản cũ,
  rollback nếu service không lên. Đã verify live: [internal machine] online
  2.3.1 (72 tool) sau nâng cấp.
- Windows/macOS Client giữ **2.3.0**, Android giữ **1.1.9**,
  MangoMCP engine giữ **0.15.0** (sản phẩm riêng).

## Server 1.4.1 — 2026-12-17 — Hủy target nâng cấp

- **Hủy target đang chờ:** dashboard gửi `{"cancel": true}` và MCP
  `machine_upgrade` nhận `cancel=true` để hủy bản đích đang chờ
  (dừng crash loop nâng cấp), ghi đúng trạng thái `cancelled`;
  hủy được phép kể cả với máy integrated stack.

## Server 1.4.0 + Client 2.3.0 — 2026-12-17 — Snapshot/rollback + Assist (không voice)

- **Snapshot đặt tên** trong `<server_root>/snapshots/<id>/`: code
  Server + toàn bộ data (registry/auth/oauth/packages/installers,
  audit, signing key, gói nâng cấp + file cài đặt) + script gốc,
  kèm `manifest.json` SHA-256/size từng file. Dashboard (Quản lý
  Server) + API `/api/snapshots*`: tạo, liệt kê, export zip, xóa,
  restore. CLI `run_server.py snapshot-create/list/validate`.
- **Restore staged ngoài tiến trình Server:** validate fail-closed
  (hash/cấu trúc JSON/code bắt buộc), tự tạo pre-restore snapshot,
  worker dừng Server, thay code+data (rename, fallback copy-sync khi
  Windows khóa thư mục), chạy lại, poll `/health`; health fail thì
  tự rollback về bản trước restore. Giữ nguyên mật khẩu quản trị,
  token Agent, OAuth, máy/scope/trạng thái duyệt, packages.
- Snapshot live `pre140-20261217` đã tạo + validate trên host ở
  Phase 1, không rollback live.
- **Assist (13 tool mới, tổng 113; Restricted 70 = 62 cũ + 8 an
  toàn):** `background_action` (Windows UIA pattern / macOS
  Accessibility AXPress+set-value / Linux AT-SPI, không di con trỏ;
  fallback Drive chỉ khi `allow_fallback=true`), `guide_marker`
  (marker/label/vòng/mũi tên, không bao giờ thao tác; Windows
  MangoOverlay, Mac/Linux overlay tkinter nếu có, không thì notify +
  tọa độ), `dry_run_action`, `screen_stream_start/poll/stop`
  (frame-diff change-gated, timestamp, downscale, crop theo app, che
  ô mật khẩu không đọc giá trị, trần băng thông), `instant_command`
  (parser text EN/VI: scroll/tab/press/click/type/open), 
  `command_batch` (tuần tự, dừng khi lỗi, recheck ref phần tử),
  safety gate xác nhận 2 bước cho gửi/xóa/thanh toán/credential,
  Esc-stop + phát hiện người dùng giành con trỏ, mode
  drive/background/guide/dry_run cưỡng chế cả tool cũ,
  `latency_metrics` (observation/transport/inference/dispatch/app/
  feedback) + dashboard/API `/api/latency` và panel Assist trong chi
  tiết máy. Không voice/STT/TTS.

## Server 1.3.3 — 2026-12-17 — Duyệt máy gán scope Full mặc định

- **Duyệt máy = Full scope mặc định:** bấm Duyệt trên dashboard, Server
  gán `desired_scope` toàn bộ 100 tool (`scope_profile: "full"`, gồm
  `powershell`/`run_command`/ghi-xóa file/quản trị) và gửi
  `apply_scope` ngay nếu máy online (offline nhận qua
  `heartbeat_ack`). Admin chọn **Restricted** ngay ở nút Duyệt thì
  scope thu hẹp 62 tool cũ (không có `powershell`...). API:
  `POST /api/machines/{id}/approve` nhận body tùy chọn
  `{"scope_profile": "full"|"restricted"}` (không gửi = full, profile
  lạ = 400); audit ghi profile + số tool. Danh sách máy hiện
  profile/số tool; đặt scope tay thì profile thành `custom`.
- Máy **pending vẫn không gọi được tool nào** như cũ — duyệt mới là
  cổng. Nhóm quyền của token Agent/OAuth không đổi (vẫn
  read/control/files/admin, cả 2 lớp đều phải cho phép).
- **Scope mặc định phía client** (áp cho bản client build tiếp theo;
  gói Win 2.2.4 đã build trước thay đổi này, chưa bump version client): Windows 62 → **100 tool** (full, khớp
  `ALL_TOOLS` của Server), Linux 40 → **59 tool** (toàn bộ tool Linux
  chạy thật; loại desktop_*/stub/`tunnel_info`), macOS giữ nguyên
  **86 tool** (đã là full macOS). File `server-client.example.json`
  Windows/Linux cập nhật theo. Máy đã cài giữ scope cũ trong file
  cho tới khi duyệt lại hoặc đặt scope trên dashboard — Server ghi
  đè bằng `desired_scope` lúc duyệt.

## Client Win 2.2.4 — 2026-12-17 — Sửa gốc lỗi ACL installer (file con DACL rỗng)

- **Lỗi 2.2.3 trên máy thật (DESKTOP-NFBO03M):** installer báo xong
  nhưng Task `MangoClient` (SYSTEM, `pythonw.exe`) trả
  `LastTaskResult=2147942405` (0x80070005 Access denied), client không
  enroll. Nguyên nhân: bước siết ACL chạy `icacls ... /grant:r
  "SYSTEM:(OI)(CI)F" "Administrators:(OI)(CI)F" /T` làm các **file
  con** (vd `C:\MangoClient\python\pythonw.exe`) có DACL rỗng, dù thư
  mục gốc đúng. Đã tái hiện đúng lỗi trên [internal machine].
- **Sửa gốc:** bước siết ACL chỉ siết thư mục gốc (không `/T`), rồi
  reset các mục con (`icacls "C:\MangoClient\*" /reset /T /C`) để thừa
  kế lại từ gốc, và kiểm chứng ACL file mẫu (`python\pythonw.exe`,
  không có thì `run_client.py`) phải chứa SYSTEM; không chứa thì cảnh
  báo rõ kèm lệnh sửa tay. Không reset chính thư mục gốc vì lệnh đó
  reset cả gốc về thừa kế từ thư mục cha, gỡ luôn siết ACL gốc (đã
  kiểm chứng trên [internal machine]).
- **Không còn báo xong giả:** bước 7 kiểm tra `LastTaskResult`; nếu
  `2147942405` hoặc không có `client.log` thì tổng kết báo **cài chưa
  hoàn tất** kèm lỗi + lệnh sửa tay + chạy lại Task, và exit 1 để GUI
  Setup báo lỗi thay vì báo xong.
- Giữ nguyên các sửa 2.2.3: ô nhập Server hostname/cổng ở mọi bản,
  chặn host ví dụ (`*.example.com`, `your-server.*`), mật khẩu GUI qua
  biến môi trường `MANGO_GUI_PASSWORD` không lên command line, bước 8
  không giết cài đặt, cài đè khác host thì xoá danh tính enroll lại.
- Server giữ nguyên 1.3.2; Mac 2.2.4 / Linux 2.2.3 không đổi.

## Client Win 2.2.3 — 2026-12-17 — Sửa installer không có ô nhập Server hostname

- **Ô nhập Server hostname/cổng ở mọi bản Windows** (chuẩn, CustomHost,
  Preconfigured nội bộ điền sẵn nhưng sửa được). Bản chuẩn 2.2.2 trên
  GitHub không có ô nhập và lặng lẽ dùng host ví dụ nên máy không
  enroll được — nay để trống hoặc host `*.example.com` bị chặn ngay
  trong GUI và trong `install_client.ps1`. Cài đè config cũ đang trỏ
  host ví dụ/host khác sẽ xoá danh tính cũ và enroll mới (pending).
- Bước 8/8 không còn chết vì ACL: version đọc từ gói nguồn trước khi
  siết ACL `C:\MangoClient`, lỗi đăng ký Uninstall chỉ cảnh báo.
- Mật khẩu GUI truyền qua biến môi trường tiến trình con, không còn
  nằm trên command line/transcript cài đặt.
- Log bước 3 hiện đúng version; kiểm tra `websockets`/`certifi` lặng,
  không in traceback; chờ `client.log` tối đa 30 giây kèm trạng thái Task.
- Server giữ nguyên 1.3.2; Mac 2.2.4 / Linux 2.2.3 không đổi.

## Server 1.3.2 + Client Win 2.2.2 / Mac 2.2.4 / Linux 2.2.3 — 2026-12-16 — Bỏ mã đăng ký, duyệt máy trên Server

- **Setup tự do, không cần mã đăng ký:** cài client là máy tự enroll,
  hiện **pending** trên dashboard (tên, IP, giờ đăng ký, cảnh báo
  trùng tên). Chưa được Quản trị viên duyệt thì không điều khiển được
  (`MACHINE_NOT_APPROVED`). Quyền quyết định máy nào vào hệ thống nằm
  ở Server như sếp Jun yêu cầu 16/12.
- Bảo vệ còn lại: tối đa 20 máy pending, rate-limit enroll theo IP,
  audit `enroll.ok`/`enroll.failed` kèm IP + tên máy + codeless,
  secret máy vẫn sinh ngẫu nhiên, lưu hash trên Server, DPAPI/Keychain/
  Secret Service trên client. Lưu ý: ai biết URL Server cũng tạo được
  máy pending giả — kiểm tra tên/IP trước khi duyệt.
- Dashboard bỏ tab "Mã đăng ký"; nút "Máy chờ duyệt (N)" lọc pending.
  Backend mã đăng ký giữ tương thích ngược: client cũ gửi mã hợp lệ
  vẫn enroll được, mã sai vẫn bị từ chối 401.
- Installer Windows bỏ ô mã đăng ký; Mac/Linux `install.sh` bỏ yêu
  cầu mã. Cài lại trên máy đã có danh tính thì giữ nguyên; config
  thiếu/hỏng danh tính thì enroll mới thành pending.

## Server 1.3.1 — 2026-12-16 — Sửa quyền token trên dashboard

- **Sửa quyền token Agent + OAuth client (mới):** mỗi dòng trong tab
  Token Agent và tab OAuth (Gemini) có nút "Sửa quyền" — đổi tên, máy
  được chạm (`*` hoặc machine_id) và nhóm tool
  (read/control/files/admin, checkbox), OAuth client sửa thêm redirect
  URI. Secret/token giữ nguyên, không phải tạo lại. API mới:
  `POST /api/agent-tokens/{id}/update` và
  `POST /api/oauth-clients/{id}/update` (đăng nhập + CSRF như mọi API
  dashboard, audit `dashboard.agent_token_update` /
  `dashboard.oauth_client_update` ghi quyền cũ/mới, không ghi secret).
- **Hiệu lực ngay:** token Agent đọc quyền trực tiếp nên áp dụng tức
  thì. OAuth client sửa quyền đồng thời cập nhật snapshot quyền trong
  code/access/refresh token đang sống, nên Gemini nhận quyền mới ngay
  không cần đăng ký lại; refresh token cũng trả đúng `scope` đã cấp
  thay vì chuỗi rỗng khi client không yêu cầu scope.
- Kiểm tra đầu vào: nhóm tool lạ/rỗng, danh sách máy rỗng, tên rỗng,
  redirect URI không hợp lệ đều bị từ chối 400 và quyền cũ giữ nguyên.

## Server 1.3.0 — 2026-12-03 — OAuth 2.0 cho Gemini / MCP client chuẩn

Gemini từ chối bearer token tĩnh khi add MCP server và bắt buộc OAuth 2.0
(client ID + client secret). Server 1.3.0 thêm authorization server OAuth
2.1 theo chuẩn MCP, **giữ nguyên** bearer agent token cũ — hai cách xác
thực cùng chạy song song trên `/mcp`.

### Server 1.3.0
- **OAuth 2.0 authorization server (mới):** authorization code + PKCE
  S256 bắt buộc, trang đăng nhập + xác nhận quyền bằng tài khoản
  dashboard admin hiện có; metadata discovery RFC 8414
  (`/.well-known/oauth-authorization-server`) và RFC 9728
  (`/.well-known/oauth-protected-resource` + `/mcp`); đăng ký client
  động RFC 7591 (`POST /oauth/register`, public client, không secret);
  `/oauth/token` (grant `authorization_code` + `refresh_token`),
  `/oauth/revoke` (RFC 7009). MCP endpoint trả 401 kèm header
  `WWW-Authenticate` trỏ tới metadata để MCP client chuẩn tự discovery.
- **OAuth client trên dashboard (tab "OAuth (Gemini)"):** tạo client với
  client ID + secret (secret chỉ hiện 1 lần, lưu hash **scrypt** như mật
  khẩu admin), gắn máy + nhóm tool giống hệt agent token (tái dùng logic
  scope), bật/tắt/xóa/xoay secret. Redirect URI của Gemini
  (`vertexaisearch.cloud.google.com/oauth-redirect` và
  `oauth-redirect.googleusercontent.com/r/...`) được chấp nhận sẵn;
  redirect khác phải đăng ký đúng từng ký tự (chống open-redirect).
- **Token:** access token 1 giờ (ngẫu nhiên 32 byte), refresh token 30
  ngày, **xoay khi dùng** (refresh cũ dùng lại bị từ chối); thu hồi/xóa
  client → mọi token của nó chết ngay. Scope `read`/`control`/`files`/
  `admin` (nhận cả tiền tố `mcp:`) map đúng nhóm tool agent token.
- **Bảo mật:** code 1 lần, 10 phút, PKCE `plain` bị từ chối; token
  request bắt buộc `resource` đúng URL MCP (RFC 8707, sai → lỗi
  `invalid_target`); rate limit `/oauth/token` 10 lần sai / 5 phút / IP,
  đăng ký động 10 lần / giờ / IP, tối đa 100 client động; audit log
  không ghi secret/token nguyên văn; URL công khai của server đổi được
  trên dashboard (mặc định `https://your-server.example.com`).
- **Tương thích:** bearer agent token cũ chạy y như trước (không đổi);
  test mới `tests/test_oauth.py` — 19 test pass (metadata, DCR, flow
  authorize code + PKCE, scope, refresh xoay, hết hạn, thu hồi, client
  bị xóa, agent token cũ). Toàn bộ test suite: 226/232 pass, 6 lỗi còn
  lại ở `test_mcp_compat` do SDK `mcp` 2.3.0 trả 2 giá trị trong khi
  test viết cho SDK cũ unpack 3 — lỗi có sẵn của test, không liên quan
  tới thay đổi này.
- **Chưa kiểm chứng:** flow đăng nhập thật trên Gemini (chỉ test bằng
  mock OAuth client local); live server đang là 1.2.3 trên máy chưa rõ
  vị trí nên **chưa deploy** — cần xác định máy chạy live server trước.

### Server 1.3.0 — merge live 1.2.3 + sửa persistence (2026-12-05)

Máy live đã tìm thấy (máy `[internal machine]`, qua kết nối MCP trực tiếp
`https://mcpserver.example.com/mcp`) và code live 1.2.3 đã sync về
`mangoserver-123-live/`. Phát hiện quan trọng: **live 1.2.3 không có
đợt hardening 01-12** (mật khẩu SHA-256 tối thiểu 4 ký tự, không CSRF,
không ký gói Ed25519, `init_server.py` ghi cứng mật khẩu "[redacted weak legacy password]") nên
tuyệt đối không lấy file live ghi đè repo — lấy repo làm nền, port
tính năng live sang, giữ nguyên hardening + OAuth.

- **Port từ live 1.2.3:** 2 file mới `server_ops.py` (validate registry
  khôi phục, đọc đuôi log, lên lịch khởi động lại Server) và
  `installers.py` (kho file cài đặt tay); `reg_no` (số thứ tự đăng ký
  vĩnh viễn) + `ensure_reg_nos()` + `restore()` trong `registry.py`;
  `ws.auto_pending` (máy trình đúng mã máy + secret không rỗng mà
  Server không có bản ghi thì tự tạo PENDING thay vì từ chối — phao
  cứu sinh khi registry mất, có thêm giới hạn số máy chờ duyệt tối đa
  của repo 1.2.2); các route `/api/backup/registry`,
  `/api/server/registry/restore`, `/api/server/restart`,
  `/api/server/logs`, `/api/downloads`, `/api/installers*`; tab
  dashboard "Quản lý Server" + "Tải về" (POST/DELETE qua CSRF như
  các API POST khác); monitor stats timeout 15s → 60s; `tunnel_info`
  vào nhóm tool read.
- **Không port (hồi quy của live):** `run_server.py` bỏ `proxy_headers`,
  `init_server.py` ghi cứng mật khẩu "[redacted weak legacy password]" — giữ bản repo.
- **machine_upgrade MỞ LẠI trên MCP (quyết định của Sếp 05-12-2026):**
  repo 1.2.2 đã bỏ vì lý do bảo mật, nhưng Sếp đã dùng nó nâng cấp cả
  đội máy ngày 02–03/12. Giữ giới hạn 60 lần/phút/token và chữ ký
  Ed25519 đi theo gói nâng cấp như luồng dashboard; chỉ token có quyền
  admin mới gọi được.
- **Sửa persistence P0 (vụ mất registry 04-12):** `JsonStore._load()`
  fail-closed — file đã có mà hỏng/rỗng/không phải JSON thì Server từ
  chối khởi động (nêu rõ file + cách khôi phục từ `data/backup/`)
  thay vì im lặng trả registry rỗng; `--data-dir` được resolve về
  tuyệt đối ngay lúc khởi động; log rõ `data_dir` + số máy đã load
  lúc khởi động (ra console/`server.log` và tab "Quản lý Server");
  auto-backup `registry.json`/`auth.json`/`packages.json` (và các
  JsonStore khác) sang `data/backup/` tối đa 1 bản/giờ/file, giữ bản
  mới nhất của mỗi giờ trong 24 giờ + bản mới nhất của mỗi ngày trong
  7 ngày; handler restore đã có sẵn validate (từ chối file rỗng) +
  sao lưu registry hiện tại trước khi thay.
- **Lưu ý:** live `server.log` có `POST /api/machine/rotate-secret
  404` vì live thiếu endpoint này mà repo 1.2.2 đã có — sau merge code
  đã có endpoint, hết 404 sau khi deploy.
- **Chưa deploy:** bản merge xong, đã sync lên [internal machine] ([internal machine]),
  chưa build installer, chưa deploy lên máy live (cần quyết định riêng).
- **Installer source 1.3.0 (2026-12-14):** cập nhật source trong
  `server-setup/` từ 1.2.2 lên 1.3.0 (install/uninstall script, GUI
  `MangoServerSetup.cs`, `app.manifest`, README; sửa kiểm tra VERSION
  trong `build_server_setup.ps1` và mở rộng danh sách `py_compile` cho
  các module 1.3.0). Chỉ cập nhật source, chưa build file
  `MangoServer-Setup-1.3.0.exe`.
- **Sửa MANIFEST + install.sh Mac (2026-12-14):** tính lại SHA-256
  trong `MANIFEST.json` (16 file, hash trên nội dung chuẩn hoá LF) và
  đổi `client-2.0/client-mac/install.sh` + `uninstall.sh` từ CRLF về
  LF (CRLF làm `sh` trên macOS/Linux báo lỗi cú pháp). Gói Mac 2.2.3
  trên dashboard vẫn chứa bản CRLF cũ — cần đóng gói lại riêng.
- **Sửa OAuth state dài của Gemini (2026-12-15):** Gemini gửi `state`
  dài hơn 1024 ký tự nên authorize bị từ chối `state qua dai`, và
  redirect lỗi không kèm `state` khiến Gemini dừng với lỗi 'The
  parameter "state" must be set in the query string'. Nâng giới hạn
  `state` lên 16384 ký tự (`MAX_STATE_LENGTH`), mọi redirect lỗi và
  redirect thành công đều trả lại `state` kèm URL-encode đúng chuẩn
  (`error`/`error_description`/`code` cũng được encode). Thêm 3 test
  trong `tests/test_oauth.py` (state 4096 ký tự được chấp nhận và echo
  nguyên vẹn, redirect lỗi kèm state, state quá giới hạn vẫn echo
  state khi báo lỗi) — 22/22 test OAuth pass.
- **Sửa nút Cho phép OAuth không có tác dụng (2026-12-16):** CSP
  `form-action 'self'` chặn trình duyệt redirect về
  `oauth-redirect.googleusercontent.com` sau khi submit form consent,
  dù server đã cấp code (bấm Cho phép trang đứng im). Trang
  `/oauth/authorize` giờ tự đặt CSP cho phép origin của `redirect_uri`
  đã kiểm tra, middleware không ghi đè CSP riêng đó; checkbox máy/nhóm
  tool của client động được đưa vào trong form. Thêm 1 test — 23/23
  test OAuth pass.

- **Trang trung gian sau consent OAuth (2026-12-16, vòng 2):** dù CSP
  `form-action` đã cho phép origin Google và đăng ký Gemini mới tinh,
  trình duyệt vẫn không tự chuyển về Gemini sau khi bấm Cho phép
  (server cấp code ok 20:05, không có request đổi token). Consent
  thành công và lỗi/trừ chối sau form POST giờ trả trang trung gian
  200 tự chuyển bằng meta refresh + JS, kèm link bấm tay tới
  `redirect_uri?code&state`, `Cache-Control: no-store`,
  `Referrer-Policy: no-referrer` — điều hướng này không qua
  `form-action` nữa. Thêm 1 test — 24/24 test OAuth pass.

## Client 2.2.1 / Server 1.2.2 — 2026-12-01 — Security hardening (P0/P1/P2)

Bản vá bảo mật toàn diện sau đợt review ngày 2026-12-01. Server 1.2.2,
Client 2.2.1. **Đọc kỹ mục "Nâng cấp" ở cuối — có thay đổi hành vi.**

### Server 1.2.2
- **Đóng enroll bằng URL (P0):** xóa hẳn `/api/enroll-request` — đăng ký
  máy mới CHỈ bằng mã đăng ký 1 lần (24h). Tối đa 20 máy chờ duyệt cùng
  lúc (đổi được trên dashboard, tab Cấu hình), rate-limit cả enroll
  thành công (30/giờ/IP), dashboard cảnh báo khi 2 máy trùng tên.
- **Chống brute-force đăng nhập (P0):** `/api/login` giới hạn 5 lần sai /
  5 phút / IP rồi khóa 15 phút. Mật khẩu admin tối thiểu **12 ký tự**
  (trước đây 4). Hash mật khẩu chuyển sang **scrypt có salt**
  (hashlib, không thêm dependency); mật khẩu cũ dạng SHA-256 vẫn đăng
  nhập được 1 lần rồi tự nâng cấp lên scrypt khi đăng nhập thành công.
  Session được rotate sau khi đăng nhập (chống session fixation).
- **Ký số gói nâng cấp (P1):** server tự tạo khóa Ed25519
  (`data/signing_key.pem`) và ký mọi gói `.zip` upload lên; client
  verify chữ ký trước khi áp dụng. Đẩy nâng cấp cần admin xác nhận tay
  trên dashboard — **token MCP không còn đẩy nâng cấp được**
  (`machine_upgrade` gỡ khỏi MCP, chỉ còn 4 tool MCP).
- **Rate limiter theo IP thật (P1):** uvicorn chạy với `proxy_headers`,
  chỉ tin `CF-Connecting-IP` / `X-Forwarded-For` khi request đến từ
  tunnel/localhost.
- **Củng cố dashboard (P1):** cookie `secure` khi qua HTTPS; middleware
  header CSP, X-Frame-Options, HSTS; CSRF token cho mọi API POST.
- **Giới hạn WS (P2):** tối đa 100 kết nối chưa xác thực, timeout xác
  thực 5s (trước đây 10s, không giới hạn); `verify_machine` dùng
  `hmac.compare_digest`; giới hạn 60 lệnh/phút/token MCP; kết quả máy
  trả về tối đa 5 MB.

### Client 2.2.1
- **Secret mã hóa bằng DPAPI (P0):** `machine_secret` và mật khẩu
  Windows trong `server-client.json` được mã hóa bằng DPAPI (chỉ tài
  khoản + máy đó giải mã được). File plaintext cũ tự migrate sang bản
  mã hóa khi client chạy lần đầu. Installer siết ACL thư mục cài đặt
  (chỉ SYSTEM + Administrators đọc được).
- **Xoay secret (P0):** secret máy tự xoay mỗi 90 ngày; admin bấm rotate
  trên dashboard thì secret mới được đẩy thẳng tới máy đang online
  (secret cũ còn hiệu lực 24h để máy đang ngắt kết nối kịp chuyển).
- **Scope mặc định thu hẹp (P0):** từ 101 tool xuống **62 tool** (34 read
  + 28 control cơ bản: chuột/bàn phím/cửa sổ/mở app). PowerShell,
  `run_command`, registry, quản lý user, ghi file... KHÔNG bật mặc
  định — bật tay khi thật sự cần. Máy cũ giữ nguyên scope 101 tool đã
  lưu trong `server-client.json`.
- **Chống MITM (P1):** `use_tls=false` chỉ cho phép với host localhost /
  IP LAN; host public bắt buộc TLS.
- **Gỡ Shell Tunnel (P2):** `mangoengine/tunnel.py` đã xóa khỏi repo
  (Client 2.x không dùng tới); tool `tunnel_info` không còn nữa.
- **Enroll bằng mã (P0):** client không còn enroll bằng URL; lần chạy
  đầu cần `--enroll-token <mã>` (hoặc `MANGO_ENROLL_TOKEN`, hoặc field
  `enrollment_token` trong `server-client.json` mà installer ghi khi
  cài máy mới — client dùng 1 lần rồi tự xóa khỏi file). Installer có
  thêm ô nhập "Mã đăng ký".

### Nâng cấp — thay đổi hành vi cần biết
- **Máy mới:** phải có mã đăng ký từ dashboard (tab Đăng ký) mới enroll
  được; enroll bằng URL không còn hoạt động.
- **Mật khẩu admin cũ:** vẫn đăng nhập được (tự nâng cấp hash lần đầu);
  mật khẩu mới cần ≥ 12 ký tự.
- **Máy cũ:** giữ scope 101 tool; secret plaintext tự migrate sang DPAPI
  rồi xoay ngay ở lần kết nối đầu (tuổi secret cũ không xác định được
  nên được tính là đã hết hạn) — máy tự kết nối lại, không cần làm gì.
- **Nâng cấp qua MCP:** không còn nữa — dùng dashboard, bấm xác nhận.
- **Gói nâng cấp cũ:** gói upload trước 1.2.2 chưa có chữ ký — client
  2.2.1 đã pin khóa sẽ từ chối; upload lại gói trên server 1.2.2.
  Lưu ý: bản nâng cấp 2.2.0 → 2.2.1 vẫn chỉ kiểm tra SHA-256 (client
  cũ chưa verify chữ ký); ký số có hiệu lực từ 2.2.1 trở đi.
- **Shell Tunnel:** đã gỡ — cần SSH thì dùng SSH riêng của máy.
- **Chưa làm:** certificate pinning / mTLS (việc lớn, cần câu chuyện
  phân phối + xoay pin) — TLS hiện vẫn dựa vào CA hệ thống.

## Client 2.2.0 / Server 1.2.1 — 2026-11-30

This release upgrades the client from 2.1.9 to 2.2.0. The server is
unchanged at 1.2.1.

### Client 2.2.0 — what changed

- **Automatic reconnect after an authentication failure.** If the
  client cannot authenticate with the server at startup, it no longer
  exits. It retries with backoff, so the machine reconnects by itself
  when the server is back (`client-2.0/client/mangoclient/agent.py`).
  Previously a failed login stopped the client and the machine stayed
  offline until someone restarted it.
- **Version bump to 2.2.0** across the client: engine version
  (`mangoclient/__init__.py`, `mangoengine/server_tools.py`), the
  installer (`client-setup-2.0/MangoClientSetup.cs`,
  `client-setup-2.0/build_client_setup.ps1`), the tests
  (`tests/test_client20.py`, `tests/test_client21.py`), the README
  files, the architecture diagram (`assets/architecture.svg`) and the
  release notes (`FILES-TO-UPLOAD.md`).
- **No behaviour change** in the server, the dashboard, the MCP
  endpoint, or the tool set (101 tools). The public package still
  ships the server 1.2.1 byte-identical to the previous release.

### Server 1.2.1 — unchanged

- Server 1.2.1 is the same code as in the previous public release.
  No server file changed in this release.

### Notes for operators upgrading from Client 2.1.9

- Install `MangoClient-Setup-2.2.0.exe` (or rebuild it with
  `client-setup-2.0/build_client_setup.ps1` as described in
  `BUILD.md`). The existing `server-client.json` keeps working; no
  configuration change is needed.
- Machines that lost connection because of a server outage now
  reconnect on their own once the server is reachable again.

## Client 2.1.9 / Server 1.2.1 — previous public release

- Mango Server 1.2.1 + Mango Client 2.1.9, published to GitHub as the
  first public release of this repository.
