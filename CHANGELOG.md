# Changelog

All notable changes to Mango Server and Mango Client are documented here.
Versions follow the pair `Server x.y.z + Client a.b.c`.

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
