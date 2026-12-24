"""Lắp ráp Mango Server 1.3.0: 1 tiến trình uvicorn, 1 cổng (mặc định 8443).

- POST /mcp        : MCP endpoint (Streamable HTTP JSON-RPC) cho Agent AI.
- WS   /ws        : WebSocket cho máy client (enrollment xong mới nối).
- GET  /dashboard : Bảng điều khiển web (đăng nhập mật khẩu quản trị).
- /api/*          : API của dashboard (+ /api/enroll cho máy mới — từ
  1.2.2 BẮT BUỘC mã đăng ký; /api/enroll-request cũ đã xóa).
- GET  /health    : kiểm tra sống (không cần xác thực).
- GET  /api/packages/signing-key : khóa công khai Ed25519 để client
  verify gói nâng cấp (khóa công khai nên public được).
- Quản lý Server (port từ live 1.2.3): GET /api/backup/registry,
  POST /api/server/registry/restore, POST /api/server/restart,
  GET /api/server/logs, GET /api/downloads, /api/installers*.
- OAuth 2.0 (1.3.0, cho Gemini/MCP client chuẩn):
  /.well-known/oauth-protected-resource[.mcp] (RFC 9728),
  /.well-known/oauth-authorization-server (RFC 8414),
  /oauth/authorize + /oauth/token + /oauth/revoke + /oauth/register (RFC 7591).

Chạy local bằng HTTP — TLS do Cloudflare Tunnel lo ở ngoài (máy ảo).
Bảo mật (1.2.2): header CSP/X-Frame-Options/HSTS cho mọi response,
CSRF token cho API POST của dashboard, giới hạn login sai, giới hạn
kết nối WS chưa xác thực (tối đa 100, chờ auth tối đa 5s).
"""
import asyncio
import json
import os
import re
import time
from contextlib import asynccontextmanager

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from . import VERSION
from .auth import AuthStore
from .dashboard import Sessions, dashboard_page, make_dashboard_routes, redirect_root
from .hub import MachineHub
from .latency import LatencyStore
from .installers import InstallerStore
from .mcp_endpoint import AuthFailLimiter, RateLimiter, Router, make_mcp_handler
from .monitor import MachineMonitor
from .oauth import OAuthStore
from .oauth import (
    authorization_server_metadata,
    oauth_authorize_get,
    oauth_authorize_post,
    oauth_register,
    oauth_revoke,
    oauth_token,
    protected_resource_metadata,
)
from .packages import (PackageSigner, PackageStore, compare_versions,
                       upgrade_block_reason)
from .registry import Registry
from .security import real_client_ip
from .snapshots import SnapshotManager
from .store import AuditLog, JsonStore

# Giới hạn kết nối WS chưa xác thực (1.2.2, R10): tối đa 100, chờ
# message auth đầu tiên tối đa 5s (trước đây 10s, không giới hạn).
MAX_PENDING_WS = 100
WS_AUTH_TIMEOUT_SECONDS = 5
# Giới hạn enroll thành công: tối đa 30 máy mới / giờ / IP
# (1.2.2, R1) — đủ cho đợt cài đặt nhiều máy cùng lúc, vẫn chặn
# kẻ tấn công đăng ký ồ ạt máy giả.
MAX_ENROLL_SUCCESS_PER_HOUR = 30
ENROLL_SUCCESS_WINDOW_SECONDS = 3600


async def _security_headers_middleware(request, call_next):
    """Thêm header bảo mật cho mọi response (1.2.2, R7).

    CSP: chỉ cho phép tài nguyên cùng origin (dashboard là 1 file HTML
    inline, không dùng CDN); X-Frame-Options DENY chống clickjacking;
    HSTS bắt buộc HTTPS (Cloudflare lo TLS ở ngoài)."""
    response = await call_next(request)
    # Trang /oauth/authorize tu dat CSP rieng (form-action cho phep origin
    # redirect_uri cua client, vd Gemini) - khong ghi de, neu khong trinh
    # duyet chan redirect sau khi bam Cho phep.
    if "content-security-policy" not in response.headers:
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; "
            "form-action 'self'")
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Strict-Transport-Security"] = (
        "max-age=31536000; includeSubDomains")
    return response


def build_app(data_dir, version: str = VERSION,
              host: str = "127.0.0.1", port: int = 8443,
              snapshot_code_dir=None, snapshot_root_dir=None,
              snapshot_start_mode=None):
    """Tạo Starlette app. `data_dir` chứa registry.json, auth.json,
    audit.jsonl, packages.json + thư mục packages/. Gọi 1 lần lúc khởi
    động Server. `host`/`port`/`data_dir` được lưu vào app.state để
    /api/config trả đúng (§1.4)."""
    data_dir = str(data_dir)
    if os.name != "nt" and not os.path.isdir(data_dir):
        # Thu muc data chua hash token/khoa ky: tao 0700 tren Linux.
        # Thu muc da co thi khong tu doi quyen (installer dat 0700).
        os.makedirs(data_dir, mode=0o700, exist_ok=True)
    registry_store = JsonStore(f"{data_dir}/registry.json", {"machines": {}})
    auth_store_raw = JsonStore(f"{data_dir}/auth.json", {
        "admin_password_sha256": "",
        "enrollment_tokens": [],
        "agent_tokens": [],
        "settings": {"enrollment_ttl_seconds": 86400},
    })
    packages_store = JsonStore(f"{data_dir}/packages.json", {"packages": {}})
    installers_store = JsonStore(f"{data_dir}/installers.json", {"installers": {}})
    audit = AuditLog(f"{data_dir}/audit.jsonl")
    registry = Registry(registry_store)
    # 1.4.0: profile full/restricted nhận tool Assist mới.
    _scope_refreshed = registry.refresh_profile_scopes()
    # Gán số thứ tự đăng ký còn thiếu cho máy cũ (đăng ký trước khi có
    # reg_no, port từ live 1.2.3): xếp theo created_at, không đổi số đã có.
    registry.ensure_reg_nos()
    auth = AuthStore(auth_store_raw)
    hub = MachineHub()
    packages = PackageStore(packages_store, f"{data_dir}/packages")
    # Kho file cài đặt tay (trang Tải về, port từ live 1.2.3): Setup .exe,
    # file Server — tách khỏi kho gói nâng cấp để không dính tới cơ chế
    # nâng cấp tự động của client.
    installers = InstallerStore(installers_store, f"{data_dir}/installers")
    # Monitor 1.2.0: ping 10s + stats 5 phút cho dashboard mới.
    monitor = MachineMonitor(registry, hub, audit)
    latency = LatencyStore()
    router = Router(registry, hub, audit, packages=packages,
                    latency=latency)
    limiter = AuthFailLimiter()
    enroll_limiter = AuthFailLimiter(max_failures=5, window_seconds=60, block_seconds=300)
    # 1.2.2: limiter cho /api/login — 5 lần sai / 5 phút / IP thì khóa
    # 15 phút (chống brute-force mật khẩu quản trị, R2).
    login_limiter = AuthFailLimiter(max_failures=5, window_seconds=300,
                                    block_seconds=900)
    # 1.2.2: rate-limit cả enroll THÀNH CÔNG theo IP (R1): kẻ tấn công
    # không thể đăng ký ồ ạt máy giả dù có mã (mã 1 lần, nhưng nhiều mã).
    enroll_success_limiter = RateLimiter(MAX_ENROLL_SUCCESS_PER_HOUR,
                                         ENROLL_SUCCESS_WINDOW_SECONDS)
    # 1.2.2: ký số gói nâng cấp (R6). Khóa riêng ở data/signing_key.pem,
    # tự tạo lần đầu; KHÔNG commit file này lên git.
    signer = PackageSigner(f"{data_dir}/signing_key.pem")
    sessions = Sessions()
    # 1.3.0: OAuth 2.0 cho Gemini/MCP client chuẩn (client, code, token
    # lưu trong data/oauth.json riêng với auth.json).
    oauth_store_raw = JsonStore(f"{data_dir}/oauth.json", {
        # Mac dinh giu nguyen ban live; cai moi tren Linux dat
        # MANGO_PUBLIC_BASE_URL (oauth.json da co thi khong bi ghi de).
        "settings": {"public_base_url": os.environ.get(
            "MANGO_PUBLIC_BASE_URL", "https://your-server.example.com")},
        "clients": [], "codes": [], "access_tokens": [], "refresh_tokens": [],
    })
    oauth = OAuthStore(oauth_store_raw)
    # File data chua tung ton tai (cai moi): ghi mac dinh ngay luc khoi
    # dong de snapshot/backup tren Server moi khong thieu registry.json
    # (truoc day file chi xuat hien sau lan ghi dau tien).
    for _store in (registry_store, auth_store_raw, packages_store,
                   installers_store, oauth_store_raw):
        if not _store.path.exists():
            _store.save()
    # 1.3.0: rate-limit cho /oauth/token — 10 lần xác thực sai / 5 phút /
    # IP thì khóa 5 phút (chống đoán client_secret / code / refresh token).
    oauth_token_limiter = AuthFailLimiter(max_failures=10, window_seconds=300,
                                          block_seconds=300)
    # 1.3.0: giới hạn đăng ký client động — 10 lần/giờ/IP.
    oauth_register_limiter = RateLimiter(10, 3600)

    # Phase 1 (ship 1.4.0): snapshot + rollback toàn bộ Server.
    snapshots = SnapshotManager(
        data_dir, code_dir=snapshot_code_dir, root_dir=snapshot_root_dir,
        version=version, host=host, port=port, audit=audit,
        start_mode=snapshot_start_mode)
    mcp_handler = make_mcp_handler(auth, router, limiter, oauth)
    dash = make_dashboard_routes()

    async def health(request):
        return JSONResponse({"status": "ok", "version": version,
                             "server": "Mango Server"})

    ws_pending = {"count": 0}  # kết nối WS chưa xác thực (1.2.2, R10)

    async def ws_handler(websocket):
        # 1.2.2: chặn kết nối WS chưa xác thực ồ ạt (tối đa 100).
        if ws_pending["count"] >= MAX_PENDING_WS:
            await websocket.close(code=1013)
            return
        ws_pending["count"] += 1
        pending_counted = True
        try:
            await websocket.accept()
        except Exception:
            ws_pending["count"] -= 1
            return
        machine_id = None
        try:
            # Message đầu tiên phải là auth, chờ tối đa 5s (1.2.2).
            first = await asyncio.wait_for(websocket.receive_text(),
                                           timeout=WS_AUTH_TIMEOUT_SECONDS)
            try:
                msg = json.loads(first)
            except Exception:
                await websocket.send_text(json.dumps(
                    {"type": "error", "error": "AUTH_INVALID"}))
                await websocket.close(code=4401)
                return
            if msg.get("type") != "auth":
                await websocket.send_text(json.dumps(
                    {"type": "error", "error": "AUTH_REQUIRED"}))
                await websocket.close(code=4401)
                return
            machine_id = str(msg.get("machine_id", ""))
            secret = str(msg.get("secret", ""))
            # 1.2.2: chấp nhận cả secret cũ trong grace 24h sau khi xoay.
            rec, via_previous = registry.verify_machine_grace(machine_id, secret)
            if rec is None:
                # 1.2.3 (port từ live): khôi phục máy cũ — máy trình đúng
                # mã máy hợp lệ (mango_ + 12 hex) nhưng Server không có
                # bản ghi (registry bị mất) thì tự tạo bản ghi PENDING
                # thay vì từ chối. Quản trị viên duyệt trên dashboard thì
                # máy trở lại đúng mã cũ. Chỉ áp dụng khi CHƯA có bản ghi
                # (không ghi đè máy đã có, tránh cướp mã máy) và secret
                # không rỗng. Thêm giới hạn của repo 1.2.2: không tạo
                # thêm pending khi đã đủ số máy chờ duyệt tối đa.
                if (secret and registry.get(machine_id) is None
                        and re.fullmatch(r"mango_[0-9a-f]{12}", machine_id)
                        and registry.pending_count()
                        < auth.get_max_pending_machines()):
                    rec = registry.enroll(name=machine_id, version="",
                                          secret=secret, machine_id=machine_id)
                    audit.append("ws.auto_pending", machine_id=machine_id,
                                 ok=True)
                else:
                    audit.append("ws.auth_failed", machine_id=machine_id, ok=False,
                                 error_code="BAD_MACHINE_CREDENTIAL")
                    await websocket.send_text(json.dumps(
                        {"type": "error", "error": "BAD_MACHINE_CREDENTIAL"}))
                    await websocket.close(code=4401)
                    return
            await hub.register(machine_id, websocket)
            ws_pending["count"] -= 1
            pending_counted = False
            # 1.2.2: máy xác thực bằng secret MỚI (không phải secret cũ
            # trong grace) sau khi bị xoay -> nó đã có secret mới, tắt
            # cờ rotation_required và xóa secret cũ ngay.
            if not via_previous and rec.get("rotation_required"):
                registry.complete_rotation(machine_id)
                rec = registry.get(machine_id) or rec
            client_ip = websocket.client.host if websocket.client else ""
            audit.append("ws.connected", machine_id=machine_id, ok=True)
            await websocket.send_text(json.dumps(
                {"type": "welcome", "machine_id": machine_id,
                 "status": rec.get("status"),
                 # 1.2.2: báo client biết secret đã bị xoay (đang dùng
                 # secret cũ trong grace, hoặc admin vừa bấm xoay) để
                 # client tự lấy secret mới.
                 "secret_rotated": bool(via_previous or rec.get("rotation_required"))}))
            while True:
                try:
                    raw = await websocket.receive_text()
                except WebSocketDisconnect:
                    break
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                mtype = msg.get("type")
                if mtype == "heartbeat":
                    registry.heartbeat(
                        machine_id,
                        version=str(msg.get("version", "")),
                        agent_connected=bool(msg.get("agent_connected", False)),
                        ip=client_ip)
                    # Nấc 2 (§2.2): client 1.1 báo thêm client_version +
                    # allowed_tools; client 1.0 không gửi -> giữ nguyên.
                    registry.update_reported(
                        machine_id,
                        client_version=msg.get("client_version"),
                        allowed_tools=msg.get("allowed_tools"))
                    rec = registry.get(machine_id) or {}
                    ack = {"type": "heartbeat_ack",
                           "server_time": int(time.time()),
                           # 1.2.2: admin vừa xoay secret (hoặc secret đã
                           # tới hạn 90 ngày) -> client tự lấy secret mới.
                           "rotation_required": bool(rec.get("rotation_required"))}
                    # desired_scope: chỉ gửi khi đã đặt VÀ khác reported.
                    desired = rec.get("desired_scope")
                    reported = list(rec.get("reported_tools") or [])
                    ack["desired_scope"] = (list(desired) if desired is not None
                                            and list(desired) != reported else None)
                    # upgrade: chỉ khi đã đặt target_version và có gói
                    # mới hơn bản client đang chạy (§4.2).
                    upgrade = None
                    target = rec.get("target_version")
                    client_version = str(rec.get("client_version") or "")
                    if target:
                        pkg = packages.get(target)
                        # Platform guard (1.4.2, phòng thủ tầng cuối):
                        # target cũ đặt trước guard mà sai nền tảng,
                        # hoặc máy integrated stack (engine 0.15.x),
                        # thì KHÔNG gửi upgrade trong ack nữa — xóa
                        # target, đánh dấu cancelled, ghi audit. Đây
                        # là đường từng đẩy gói Linux xuống PCA mỗi
                        # heartbeat gây crash loop.
                        blocked = upgrade_block_reason(
                            rec, pkg if pkg is not None else target)
                        if blocked is not None:
                            code, _message = blocked
                            registry.set_target_version(machine_id, None)
                            registry.set_upgrade_status(
                                machine_id, "cancelled")
                            audit.append(
                                "ws.upgrade_blocked",
                                machine_id=machine_id,
                                target_version=target,
                                error_code=code, ok=False)
                            target = None
                            pkg = None
                    if target:
                        pkg = packages.get(target)
                        if (pkg is not None
                                and compare_versions(target, client_version) > 0):
                            upgrade = {
                                "version": pkg["version"],
                                "sha256": pkg.get("sha256", ""),
                                "size": int(pkg.get("size", 0)),
                                "requires_restart": bool(pkg.get("requires_restart", False)),
                                # 1.2.2: chữ ký Ed25519 — client verify
                                # trước khi áp dụng (gói cũ chưa ký có
                                # signature rỗng, client sẽ từ chối).
                                "signature": pkg.get("signature", ""),
                            }
                    ack["upgrade"] = upgrade
                    # Client vừa chạy lại với đúng bản đích -> xong nâng cấp.
                    if (target and client_version
                            and compare_versions(target, client_version) == 0):
                        registry.set_target_version(machine_id, None)
                        registry.set_upgrade_status(machine_id, "done")
                    await websocket.send_text(json.dumps(ack))
                elif mtype == "upgrade_status":
                    # Client báo tiến độ nâng cấp (§4.2): downloading /
                    # applying / done / failed.
                    status = str(msg.get("status", ""))
                    version = str(msg.get("version", ""))
                    if registry.set_upgrade_status(machine_id, status):
                        audit.append("ws.upgrade_status", machine_id=machine_id,
                                     version=version, status=status, ok=True)
                elif mtype == "result":
                    hub.handle_result(msg)
                elif mtype == "bye":
                    break
        except asyncio.TimeoutError:
            try:
                await websocket.close(code=4401)
            except Exception:
                pass
        except Exception:
            pass
        finally:
            # Kết nối đóng trước khi xác thực xong vẫn đang tính trong
            # số WS chờ (đã trừ ở bước register nếu xác thực thành công).
            if pending_counted:
                ws_pending["count"] -= 1
            if machine_id:
                await hub.unregister(machine_id, websocket)
                audit.append("ws.disconnected", machine_id=machine_id, ok=True)

    app = Starlette(routes=[
        Route("/", redirect_root),
        Route("/health", health, methods=["GET"]),
        Route("/mcp", mcp_handler, methods=["GET", "POST", "DELETE", "OPTIONS"]),
        Route("/", mcp_handler, methods=["POST", "OPTIONS"]),
        Route("/dashboard", dashboard_page, methods=["GET"]),
        Route("/api/login", dash["login"], methods=["POST"]),
        Route("/api/logout", dash["logout"], methods=["POST"]),
        Route("/api/status", dash["status"], methods=["GET"]),
        Route("/api/config", dash["config"], methods=["GET"]),
        Route("/api/config/change-password", dash["config_change_password"],
              methods=["POST"]),
        Route("/api/config/enrollment-ttl", dash["config_enrollment_ttl"],
              methods=["POST"]),
        Route("/api/config/max-pending-machines", dash["config_max_pending"],
              methods=["POST"]),
        Route("/api/machines", dash["machines"], methods=["GET"]),
        Route("/api/machines/overview", dash["overview"], methods=["GET"]),
        Route("/api/machines/scan-now", dash["scan_now"], methods=["POST"]),
        # Route cụ thể phải đứng TRƯỚC /api/machines/{machine_id}/{action}
        # (Starlette khớp theo thứ tự; route {action} sẽ nuốt "scope",
        # "upgrade", "restart", "call", "admin" nếu đứng trước).
        Route("/api/machines/{machine_id}/scope", dash["machine_scope_get"],
              methods=["GET"]),
        Route("/api/machines/{machine_id}/scope", dash["machine_scope_set"],
              methods=["POST"]),
        Route("/api/machines/{machine_id}/upgrade", dash["machine_upgrade"],
              methods=["POST"]),
        Route("/api/machines/{machine_id}/restart", dash["machine_restart"],
              methods=["POST"]),
        Route("/api/machines/{machine_id}/call", dash["machine_call"],
              methods=["POST"]),
        Route("/api/machines/{machine_id}/admin", dash["machine_admin"],
              methods=["POST"]),
        Route("/api/machines/{machine_id}/{action}", dash["machine_action"],
              methods=["POST"]),
        Route("/api/enrollment", dash["enrollment_list"], methods=["GET"]),
        Route("/api/enrollment", dash["enrollment_create"], methods=["POST"]),
        Route("/api/enrollment/revoke", dash["enrollment_revoke"], methods=["POST"]),
        Route("/api/agent-tokens", dash["agent_token_list"], methods=["GET"]),
        Route("/api/agent-tokens", dash["agent_token_create"], methods=["POST"]),
        Route("/api/agent-tokens/{token_id}/{action}", dash["agent_token_action"],
              methods=["POST"]),
        # 1.3.0: OAuth client cho Gemini/MCP client chuẩn.
        Route("/api/oauth-clients", dash["oauth_client_list"], methods=["GET"]),
        Route("/api/oauth-clients", dash["oauth_client_create"], methods=["POST"]),
        Route("/api/oauth-clients/{client_id}/{action}", dash["oauth_client_action"],
              methods=["POST"]),
        Route("/api/oauth-settings", dash["oauth_settings_get"], methods=["GET"]),
        Route("/api/oauth-settings", dash["oauth_settings_set"], methods=["POST"]),
        Route("/api/audit", dash["audit_list"], methods=["GET"]),
        Route("/api/latency", dash["latency"], methods=["GET"]),
        # 1.2.3 (port từ live): sao lưu/khôi phục registry, khởi động lại
        # Server, xem log Server.
        Route("/api/backup/registry", dash["backup_registry"], methods=["GET"]),
        Route("/api/server/registry/restore", dash["server_registry_restore"],
              methods=["POST"]),
        Route("/api/server/restart", dash["server_restart"], methods=["POST"]),
        Route("/api/server/logs", dash["server_logs"], methods=["GET"]),
        # Phase 1 (ship 1.4.0): snapshot + rollback toàn bộ Server.
        Route("/api/snapshots", dash["snapshots_list"], methods=["GET"]),
        Route("/api/snapshots", dash["snapshots_create"], methods=["POST"]),
        Route("/api/snapshots/{snapshot_id}", dash["snapshot_detail"],
              methods=["GET"]),
        Route("/api/snapshots/{snapshot_id}/export", dash["snapshot_export"],
              methods=["GET"]),
        Route("/api/snapshots/{snapshot_id}/restore", dash["snapshot_restore"],
              methods=["POST"]),
        Route("/api/snapshots/{snapshot_id}/delete", dash["snapshot_delete"],
              methods=["POST"]),
        Route("/api/packages", dash["packages_list"], methods=["GET"]),
        Route("/api/packages", dash["packages_upload"], methods=["POST"]),
        Route("/api/packages/{version}", dash["packages_delete"],
              methods=["DELETE"]),
        Route("/api/packages/{version}/download", dash["packages_download"],
              methods=["GET"]),
        # 1.2.3 (port từ live): trang Tải về — file cài đặt tay.
        Route("/api/downloads", dash["downloads"], methods=["GET"]),
        Route("/api/installers", dash["installers_list"], methods=["GET"]),
        Route("/api/installers", dash["installers_upload"], methods=["POST"]),
        Route("/api/installers/{name}", dash["installers_delete"],
              methods=["DELETE"]),
        Route("/api/installers/{name}/download", dash["installers_download"],
              methods=["GET"]),
        # 1.2.2: khóa công khai Ed25519 (public) để client verify gói.
        Route("/api/packages/signing-key", dash["signing_key"], methods=["GET"]),
        Route("/api/enroll", dash["enroll"], methods=["POST"]),
        # 1.2.2: máy tự xoay secret (xác thực bằng secret hiện tại).
        Route("/api/machine/rotate-secret", dash["rotate_secret_self"],
              methods=["POST"]),
        # 1.3.0: OAuth 2.0 — metadata discovery (RFC 8414 + RFC 9728)
        # và các endpoint authorize/token/revoke/register (RFC 7591).
        Route("/.well-known/oauth-protected-resource",
              protected_resource_metadata, methods=["GET"]),
        Route("/.well-known/oauth-protected-resource/mcp",
              protected_resource_metadata, methods=["GET"]),
        Route("/.well-known/oauth-authorization-server",
              authorization_server_metadata, methods=["GET"]),
        Route("/oauth/register", oauth_register, methods=["POST"]),
        Route("/oauth/authorize", oauth_authorize_get, methods=["GET"]),
        Route("/oauth/authorize", oauth_authorize_post, methods=["POST"]),
        Route("/oauth/token", oauth_token, methods=["POST"]),
        Route("/oauth/revoke", oauth_revoke, methods=["POST"]),
        WebSocketRoute("/ws", ws_handler),
    ], lifespan=_lifespan, middleware=[
        Middleware(BaseHTTPMiddleware, dispatch=_security_headers_middleware),
    ])
    app.state.version = version
    app.state.started_at = time.time()
    app.state.server_host = host
    app.state.server_port = port
    app.state.data_dir = data_dir
    app.state.registry = registry
    app.state.auth = auth
    app.state.audit = audit
    app.state.hub = hub
    app.state.monitor = monitor
    app.state.packages = packages
    app.state.installers = installers
    app.state.signer = signer
    app.state.router = router
    app.state.limiter = limiter
    app.state.enroll_limiter = enroll_limiter
    app.state.login_limiter = login_limiter
    app.state.enroll_success_limiter = enroll_success_limiter
    app.state.oauth = oauth
    app.state.oauth_token_limiter = oauth_token_limiter
    app.state.oauth_register_limiter = oauth_register_limiter
    app.state.sessions = sessions
    app.state.snapshots = snapshots
    app.state.latency = latency
    if _scope_refreshed:
        audit.append("server.scope_profile_refresh", ok=True,
                     count=_scope_refreshed)
    return app


@asynccontextmanager
async def _lifespan(app):
    """Khởi động/dừng monitor 1.2.0 cùng Server (Starlette >= 1.0 chỉ còn
    cách lifespan, không còn add_event_handler/on_startup)."""
    monitor = app.state.monitor
    await monitor.start()
    try:
        yield
    finally:
        await monitor.stop()
