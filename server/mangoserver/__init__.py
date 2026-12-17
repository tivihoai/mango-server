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
"""
VERSION = "1.4.0"
