"""Mango Server 1.4 — package chính của Server.

Server chạy trên máy ảo Windows 10 (thư mục C:\\MangoMCPServer\\), cổng
mặc định 8443 (HTTP local — TLS do Cloudflare Tunnel lo), 1 tiến trình
duy nhất phục vụ: MCP endpoint (/mcp), WebSocket cho client (/ws),
dashboard web (/dashboard + /api/*).

Mới ở 1.2.0: dashboard theo mẫu AgentPCManagement (thẻ tổng quan, bảng
máy đầy đủ CPU/RAM/GPU/ổ đĩa, tab Dashboard/Báo cáo/Logs máy/Nhật ký),
monitor nền ping mỗi 10s + stats (system_info) mỗi 5 phút.

Mới ở 1.3.0: OAuth 2.0 cho Gemini/MCP client chuẩn (xem oauth.py).

Mới ở 1.3.2: máy mới enroll KHÔNG cần mã đăng ký — cài client xong máy
tự xuất hiện ở trạng thái pending, quản trị viên duyệt trên dashboard
thì mới điều khiển được (mã đăng ký cũ vẫn dùng được nếu client gửi).

Mới ở 1.3.3: duyệt máy gán scope mặc định Full (toàn bộ 100 tool);
admin có thể chọn Restricted (62 tool thu hẹp cũ) lúc duyệt. Máy
pending vẫn không gọi được tool nào.

Mới ở 1.4.0: snapshot/rollback toàn bộ Server; Assist (client 2.3.0):
background UIA/AX/AT-SPI, guide/dry-run marker, frame-diff stream che
ô mật khẩu, instant command, command batch, safety gate xác nhận 2
bước, latency metrics + dashboard/API. Không voice.

Mới ở 1.4.2: platform guard nâng cấp — target trống chọn gói mới
nhất đúng nền tảng máy, gói sai nền tảng bị từ chối
(PLATFORM_MISMATCH), máy integrated stack engine 0.15.x (PC1/PCA)
không nhận gói client zip qua dashboard/MCP (INTEGRATED_STACK),
heartbeat ack tự hủy target cũ sai nền tảng, hủy target ghi đúng
trạng thái cancelled.

Mới ở 1.4.3: tương thích Claude custom connector — callback
claude.ai được chấp nhận sẵn, GET/OPTIONS /mcp chưa xác thực trả
401 discovery (không 405), request discovery không token không tính
vào rate limiter, scope offline_access, iss trong authorize
response, URL domain-only cũng dùng được như /mcp.
"""
VERSION = "1.4.3"
