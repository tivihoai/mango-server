"""Dashboard web của Mango Server 1.3.0.

Một trang HTML duy nhất tại /dashboard (không dùng thư viện ngoài, chỉ
fetch API). Đăng nhập bằng mật khẩu quản trị Server, phiên lưu bằng
cookie HttpOnly + Secure (ms_session), hết hạn sau 12 giờ. Mọi API
POST của dashboard yêu cầu CSRF token (header X-CSRF-Token) gắn với
phiên; phiên được xoay (đổi session id) ngay sau khi đăng nhập.

Dashboard cho Quản trị viên:
- Xem danh sách máy (tên, trạng thái duyệt, online/offline, bản).
- Bấm vào máy: xem chi tiết, duyệt/từ chối/thu hồi/xóa, xoay secret,
  gửi 1 lệnh tool, gửi lệnh quản trị (disconnect/status).
- Duyệt/từ chối máy mới: từ 1.3.2 máy cài client xong tự enroll
  KHÔNG cần mã đăng ký và nằm ở trạng thái chờ duyệt (pending) —
  quản trị viên duyệt trên dashboard thì mới điều khiển được. Từ
  1.3.3 duyệt máy gán scope mặc định Full (toàn bộ tool); admin có
  thể chọn Restricted (62 tool thu hẹp) ngay ở nút Duyệt. Token
  Agent và OAuth client (1.3.0, cho Gemini/MCP client chuẩn).
- Quản lý Server (1.3.0, port từ live 1.2.3): sao lưu/khôi phục registry,
  khởi động lại Server, xem log Server; trang Tải về: tải file cài đặt
  (APK, gói client, Setup .exe, file Server).
- Xem nhật ký (metadata) và trạng thái Server.
- KHÔNG hiện mật khẩu Windows hay secret máy (2 thứ đó không có trên
  Server; secret máy/token chỉ hiện ĐÚNG 1 lần lúc tạo).

Mọi API (trừ /api/login, /api/enroll và /api/packages/signing-key)
đều yêu cầu session hợp lệ. /api/enroll từ 1.3.2 KHÔNG bắt buộc mã
đăng ký: không gửi mã (hoặc mã rỗng) thì máy vào trạng thái pending
chờ duyệt; client cũ vẫn gửi mã thì mã phải hợp lệ và bị tiêu thụ
như trước (tương thích ngược). API tạo/thu hồi mã đăng ký vẫn giữ ở
backend cho client cũ, chỉ bỏ khỏi giao diện dashboard.
"""
import hashlib
import json
import os
import shutil
import time

from starlette.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
)

from .security import new_token, real_client_ip
from .server_ops import (
    MAX_LOG_LINES,
    schedule_server_restart,
    server_root,
    tail_log,
    unwrap_registry_data,
    validate_registry_data,
)

SESSION_TTL_SECONDS = 12 * 3600  # phiên dashboard hết hạn sau 12 giờ
MAX_PACKAGE_BYTES = 200 * 1024 * 1024  # gói client tối đa 200MB (§4.4)


class Sessions:
    """Phiên đăng nhập dashboard, lưu trong bộ nhớ (Server restart thì
    đăng nhập lại — chấp nhận được ở 1.0).

    Mỗi phiên có 1 CSRF token riêng (1.2.2): frontend gửi kèm header
    X-CSRF-Token cho mọi API POST; server từ chối nếu token sai.
    Session id được xoay sau khi đăng nhập (chống session fixation)."""

    def __init__(self):
        self._sessions = {}  # session_id -> {"created": ts, "csrf": str}

    def create(self) -> str:
        sid = new_token(24)
        self._sessions[sid] = {"created": time.time(),
                               "csrf": new_token(24)}
        return sid

    def valid(self, sid: str) -> bool:
        if not sid:
            return False
        rec = self._sessions.get(sid)
        if rec is None:
            return False
        if time.time() - rec["created"] > SESSION_TTL_SECONDS:
            del self._sessions[sid]
            return False
        return True

    def destroy(self, sid: str) -> None:
        self._sessions.pop(sid, None)

    def csrf_token(self, sid: str) -> str:
        """CSRF token của phiên (rỗng nếu phiên không hợp lệ)."""
        rec = self._sessions.get(sid)
        return rec["csrf"] if rec else ""

    def valid_csrf(self, sid: str, token: str) -> bool:
        """Kiểm tra CSRF token gắn với phiên (so sánh an toàn)."""
        import hmac
        rec = self._sessions.get(sid)
        if rec is None or not token:
            return False
        return hmac.compare_digest(str(token), rec["csrf"])

    def rotate(self, sid: str) -> str:
        """Đổi session id mới (giữ nguyên CSRF token), trả id mới.
        Dùng sau khi đăng nhập thành công để chống session fixation."""
        rec = self._sessions.pop(sid, None)
        if rec is None:
            return self.create()
        new_sid = new_token(24)
        self._sessions[new_sid] = rec
        return new_sid


def _session_id(request) -> str:
    return request.cookies.get("ms_session", "")


def _need_auth(request):
    """Trả None nếu session hợp lệ, ngược lại trả JSONResponse 401."""
    sessions = request.app.state.sessions
    if sessions.valid(_session_id(request)):
        return None
    return JSONResponse({"error": "unauthorized",
                         "message": "Dang nhap bang mat khau quan tri truoc"},
                        status_code=401)


def _need_auth_post(request):
    """Như _need_auth, cộng kiểm tra CSRF token cho API POST (1.2.2).

    Thứ tự: session trước (401 nếu chưa đăng nhập), CSRF sau (403).
    Header: X-CSRF-Token, lấy từ response /api/login hoặc cookie ms_csrf."""
    err = _need_auth(request)
    if err is not None:
        return err
    sessions = request.app.state.sessions
    if not sessions.valid_csrf(_session_id(request),
                               request.headers.get("x-csrf-token", "")):
        return JSONResponse({"error": "csrf",
                             "message": "Thieu hoac sai CSRF token"},
                            status_code=403)
    return None


def _json_ok(payload, status_code: int = 200):
    return JSONResponse(payload, status_code=status_code)


def _json_err(message: str, status_code: int = 400):
    return JSONResponse({"error": message}, status_code=status_code)


def make_dashboard_routes():
    """Trả dict các handler API. Dùng closure lấy state từ request.app."""
    from . import toolgroups
    from .auth import make_machine_credential
    from .hub import CallError
    from .security import summarize_args

    async def login(request):
        try:
            body = await request.json()
        except Exception:
            return _json_err("Yeu cau khong hop le", 400)
        auth = request.app.state.auth
        st = request.app.state
        # 1.2.2: chống brute-force — 5 lần sai / 5 phút / IP thì khóa 15 phút.
        limiter = getattr(st, "login_limiter", None)
        client_ip = real_client_ip(request)
        if limiter is not None and limiter.is_blocked(client_ip):
            st.audit.append("dashboard.login", actor="admin", ok=False,
                            error_code="RATE_LIMITED")
            return _json_err("Qua nhieu lan dang nhap sai, thu lai sau 15 phut", 429)
        if auth.verify_admin_password(str(body.get("password", ""))):
            if limiter is not None:
                limiter.record_success(client_ip)
            # Xoay session ngay sau khi đăng nhập (chống session fixation).
            sid = st.sessions.rotate(_session_id(request))
            csrf = st.sessions.csrf_token(sid)
            resp = _json_ok({"ok": True, "csrf_token": csrf})
            # 1.2.2: cookie secure=True khi truy cập qua HTTPS (qua
            # Cloudflare Tunnel; uvicorn bật proxy_headers nên scheme
            # phản ánh đúng). Truy cập trực tiếp bằng HTTP (LAN/test)
            # thì cookie không secure — lúc đó mật khẩu cũng đã đi
            # bằng HTTP rồi nên không mất thêm gì; luôn dùng HTTPS
            # qua tunnel cho dashboard thật.
            secure_cookie = request.url.scheme == "https"
            resp.set_cookie("ms_session", sid, httponly=True, samesite="lax",
                            path="/", max_age=SESSION_TTL_SECONDS,
                            secure=secure_cookie)
            # CSRF token để JS đọc được (không httponly) — không phải
            # bí mật, chỉ để chứng minh request từ trang dashboard.
            resp.set_cookie("ms_csrf", csrf, samesite="lax", path="/",
                            max_age=SESSION_TTL_SECONDS, secure=secure_cookie)
            st.audit.append("dashboard.login", actor="admin", ok=True)
            return resp
        if limiter is not None:
            limiter.record_failure(client_ip)
        st.audit.append("dashboard.login", actor="admin", ok=False,
                        error_code="WRONG_PASSWORD")
        return _json_err("Mat khau khong dung", 401)

    async def logout(request):
        # CSRF cho logout khi đang đăng nhập (chống trang khác tự
        # đăng xuất admin); chưa đăng nhập thì vẫn xóa cookie cho sạch.
        err = _need_auth_post(request)
        if err is not None and err.status_code != 401:
            return err
        request.app.state.sessions.destroy(_session_id(request))
        resp = _json_ok({"ok": True})
        resp.delete_cookie("ms_session", path="/")
        resp.delete_cookie("ms_csrf", path="/")
        return resp

    async def status(request):
        err = _need_auth(request)
        if err:
            return err
        st = request.app.state
        return _json_ok({
            "version": st.version,
            "uptime_seconds": int(time.time() - st.started_at),
            "machines_total": len(st.registry.list_public()),
            "machines_online": sum(
                1 for m in st.registry.list_public() if m["online"]),
            "machines_pending": sum(
                1 for m in st.registry.list_public() if m["status"] == "pending"),
            "ws_connected": len(st.hub.connected_machines()),
            "admin_password_set": st.auth.admin_password_set(),
        })

    async def machines(request):
        err = _need_auth(request)
        if err:
            return err
        st = request.app.state
        return _json_ok({"machines": st.registry.list_public(),
                         # 1.2.2: tên bị trùng — cảnh báo admin khỏi duyệt
                         # nhầm máy giả mạo tên máy thật (R1).
                         "duplicate_names": st.registry.duplicate_names(),
                         "pending_count": st.registry.pending_count(),
                         "max_pending_machines": st.auth.get_max_pending_machines()})

    # ----- Dashboard 1.2.0 (mẫu AgentPCManagement) -----
    async def overview(request):
        """Tổng quan gộp cho dashboard mới: registry + ping (10s) + stats
        (5 phút) của từng máy. Frontend poll mỗi 10s; stats chỉ đổi khi
        monitor chạy lượt 5 phút (server cache, không gọi máy liên tục)."""
        err = _need_auth(request)
        if err:
            return err
        monitor = getattr(request.app.state, "monitor", None)
        if monitor is None:
            return _json_ok({"machines": request.app.state.registry.list_public(),
                             "counts": {"total": 0, "online": 0, "offline": 0,
                                        "ssh_open": 0, "rdp_open": 0, "pending": 0},
                             "last_scan_at": 0, "last_stats_at": 0,
                             "scan_count": 0, "history": []})
        return _json_ok(monitor.overview())

    async def scan_now(request):
        """Nút "Quét ngay": chạy 1 lượt ping + stats ngay (không chờ nhịp
        10s/5 phút). Chạy nền để không chặn request quá lâu."""
        err = _need_auth_post(request)
        if err:
            return err
        monitor = getattr(request.app.state, "monitor", None)
        if monitor is None:
            return _json_err("Monitor chua chay", 503)
        import asyncio
        asyncio.create_task(monitor.scan_now())
        request.app.state.audit.append("dashboard.scan_now", actor="admin",
                                       ok=True)
        return _json_ok({"ok": True, "message": "Dang quet, tai lai sau vai giay"})

    async def machine_action(request):
        err = _need_auth_post(request)
        if err:
            return err
        machine_id = request.path_params["machine_id"]
        action = request.path_params["action"]
        st = request.app.state
        if action in ("approve", "reject", "revoke"):
            status = {"approve": "approved", "reject": "rejected",
                      "revoke": "revoked"}[action]
            # 1.3.3: duyệt máy nhận body tùy chọn
            # {"scope_profile": "full"|"restricted"} — không gửi thì
            # mặc định "full" (toàn bộ tool). Profile lạ -> 400,
            # máy giữ nguyên trạng thái pending.
            try:
                body = await request.json()
            except Exception:
                body = {}
            if not isinstance(body, dict):
                body = {}
            profile = body.get("scope_profile") or None
            if action == "approve" and profile is not None \
                    and (not isinstance(profile, str)
                         or profile not in toolgroups.SCOPE_PROFILES):
                return _json_err(
                    "scope_profile khong hop le (chi 'full' hoac "
                    "'restricted')", 400)
            try:
                ok = st.registry.set_status(
                    machine_id, status, by="admin",
                    scope_profile=profile if action == "approve" else None)
            except ValueError as exc:
                return _json_err(str(exc), 400)
            if not ok:
                return _json_err("Khong tim thay may", 404)
            if action == "revoke":
                await st.hub.send_admin(machine_id, "disconnect",
                                        "Credential da bi thu hoi")
            rec = st.registry.get(machine_id)
            extra = {}
            if action == "approve":
                # Gửi scope mới cho máy đang online áp dụng ngay;
                # máy offline nhận qua heartbeat_ack khi nối lại.
                desired = list(rec.get("desired_scope") or [])
                sent = await st.hub.send_apply_scope(machine_id, desired)
                extra = {"scope_profile": rec.get("scope_profile"),
                         "scope_count": len(desired),
                         "sent_to_machine": sent}
            st.audit.append(f"dashboard.machine_{action}", actor="admin",
                            machine_id=machine_id, ok=True, **extra)
            return _json_ok({"ok": True,
                             "machine": st.registry.public(rec), **extra})
        if action == "delete":
            ok = st.registry.delete(machine_id)
            if not ok:
                return _json_err("Khong tim thay may", 404)
            await st.hub.send_admin(machine_id, "disconnect", "May da bi xoa")
            st.audit.append("dashboard.machine_delete", actor="admin",
                            machine_id=machine_id, ok=True)
            return _json_ok({"ok": True})
        if action == "rotate-secret":
            rec = st.registry.get(machine_id)
            if rec is None:
                return _json_err("Khong tim thay may", 404)
            # 1.2.2: xoay secret — secret cũ còn hiệu lực 24h (grace) để
            # máy kịp lấy secret mới. Gửi secret mới cho máy đang online
            # qua WS để nó áp dụng ngay; máy offline sẽ tự xoay khi nối
            # lại (cờ rotation_required). Secret mới chỉ trả 1 lần này.
            _, secret = make_machine_credential()
            st.registry.rotate_secret(machine_id, secret)
            sent = await st.hub.send_admin(
                machine_id, "rotate_secret",
                json.dumps({"secret": secret}))
            st.audit.append("dashboard.machine_rotate_secret", actor="admin",
                            machine_id=machine_id, ok=True, sent=sent)
            return _json_ok({"ok": True, "machine_id": machine_id, "secret": secret,
                             "sent_to_machine": sent,
                             "note": "Secret cu con hieu luc 24h. May online se tu doi secret moi; may offline phai lay secret moi khi noi lai."})
        return _json_err("Hanh dong khong hop le", 400)

    async def machine_call(request):
        err = _need_auth_post(request)
        if err:
            return err
        machine_id = request.path_params["machine_id"]
        try:
            body = await request.json()
        except Exception:
            return _json_err("Yeu cau khong hop le", 400)
        tool = str(body.get("tool", ""))
        args = body.get("args", {}) or {}
        st = request.app.state
        rec = st.registry.get(machine_id)
        if rec is None:
            return _json_err("Khong tim thay may", 404)
        if rec.get("status") != "approved":
            return _json_err(f"May chua duoc duyet (trang thai: {rec.get('status')})", 403)
        # Scope máy cũng enforce ở Server (như đường MCP): tool ngoài
        # desired_scope không tới máy, kể cả khi client chưa áp scope.
        desired = rec.get("desired_scope")
        if desired is not None and tool not in desired:
            st.audit.append("dashboard.machine_call", actor="admin:dashboard",
                            machine_id=machine_id, tool=tool, ok=False,
                            error_code="TOOL_NOT_IN_SCOPE")
            return _json_err(
                f"TOOL_NOT_IN_SCOPE: Tool {tool} khong nam trong scope cua may",
                403)
        if not st.hub.is_connected(machine_id) or not st.registry.is_online(rec):
            return _json_err("May khong online", 503)
        # 1.2.2 (R9): dashboard cũng phải qua kiểm tra tool group
        # server-side (trước đây chỉ client tự kiểm tra scope của nó).
        # Dashboard là admin nên được gọi mọi tool đã biết — tool lạ
        # bị chặn ngay thay vì tới máy mới lỗi.
        if tool not in toolgroups.ALL_TOOLS:
            return _json_err(f"Tool khong ton tai: {tool}", 400)
        import time as _time
        _t0 = _time.time()
        try:
            result = await st.hub.call(machine_id, tool, args)
        except CallError as exc:
            _ms = round((_time.time() - _t0) * 1000, 2)
            if getattr(st, "latency", None) is not None:
                st.latency.record(machine_id, tool,
                                  {"transport_ms": _ms, "total_ms": _ms},
                                  ok=False, actor="dashboard")
            st.audit.append("dashboard.machine_call", actor="admin:dashboard",
                            machine_id=machine_id, tool=tool, ok=False,
                            error_code=exc.code, latency_ms=_ms,
                            args=summarize_args(args))
            return _json_err(f"{exc.code}: {exc.message}", 502)
        _ms = round((_time.time() - _t0) * 1000, 2)
        if getattr(st, "latency", None) is not None:
            st.latency.record(machine_id, tool,
                              {"transport_ms": _ms, "total_ms": _ms},
                              ok=True, actor="dashboard")
        st.audit.append("dashboard.machine_call", actor="admin:dashboard",
                        machine_id=machine_id, tool=tool, ok=True,
                        latency_ms=_ms, args=summarize_args(args))
        return _json_ok({"ok": True, "result": result})

    async def machine_admin(request):
        err = _need_auth_post(request)
        if err:
            return err
        machine_id = request.path_params["machine_id"]
        try:
            body = await request.json()
        except Exception:
            return _json_err("Yeu cau khong hop le", 400)
        action = str(body.get("action", ""))
        if action not in ("disconnect", "status"):
            return _json_err("Hanh dong khong hop le", 400)
        sent = await request.app.state.hub.send_admin(
            machine_id, action, str(body.get("message", "")))
        return _json_ok({"ok": sent})

    # API mã đăng ký giữ lại cho client cũ (tương thích ngược) —
    # dashboard 1.3.2 không còn giao diện tạo mã nữa.
    async def enrollment_list(request):
        err = _need_auth(request)
        if err:
            return err
        return _json_ok({"tokens": request.app.state.auth.list_enrollment_tokens()})

    async def enrollment_create(request):
        err = _need_auth_post(request)
        if err:
            return err
        try:
            body = await request.json()
        except Exception:
            body = {}
        label = str(body.get("label", ""))
        token = request.app.state.auth.create_enrollment_token(label)
        request.app.state.audit.append("dashboard.enrollment_create",
                                       actor="admin", label=label, ok=True)
        # Mã chỉ hiện 1 lần này.
        return _json_ok({"ok": True, "token": token,
                         "expires_in_seconds": request.app.state.auth.get_enrollment_ttl()})

    async def enrollment_revoke(request):
        err = _need_auth_post(request)
        if err:
            return err
        try:
            body = await request.json()
        except Exception:
            return _json_err("Yeu cau khong hop le", 400)
        ok = request.app.state.auth.revoke_enrollment_token(
            str(body.get("token_sha256", "")))
        return _json_ok({"ok": ok})

    async def agent_token_list(request):
        err = _need_auth(request)
        if err:
            return err
        return _json_ok({"tokens": request.app.state.auth.list_agent_tokens()})

    async def agent_token_create(request):
        err = _need_auth_post(request)
        if err:
            return err
        try:
            body = await request.json()
        except Exception:
            return _json_err("Yeu cau khong hop le", 400)
        name = str(body.get("name", "agent"))
        machines = body.get("machines", ["*"])
        groups = body.get("tool_groups", ["read"])
        if not isinstance(machines, list) or not isinstance(groups, list):
            return _json_err("machines va tool_groups phai la danh sach", 400)
        rec, token = request.app.state.auth.create_agent_token(name, machines, groups)
        request.app.state.audit.append("dashboard.agent_token_create",
                                       actor="admin", name=name, ok=True)
        # Token chỉ hiện 1 lần này.
        return _json_ok({"ok": True, "token": token,
                         "record": request.app.state.auth.list_agent_tokens()[-1]})

    async def agent_token_action(request):
        err = _need_auth_post(request)
        if err:
            return err
        token_id = request.path_params["token_id"]
        action = request.path_params["action"]
        auth = request.app.state.auth
        if action == "update":
            # 1.3.1: sua ten/may/nhom tool, giu nguyen token.
            try:
                body = await request.json()
            except Exception:
                return _json_err("Yeu cau khong hop le", 400)
            old = next((t for t in auth.list_agent_tokens()
                        if t["id"] == token_id), None)
            if old is None:
                return _json_err("Khong tim thay token", 404)
            try:
                rec = auth.update_agent_token(
                    token_id, name=body.get("name"),
                    machines=body.get("machines"),
                    tool_groups=body.get("tool_groups"))
            except ValueError as exc:
                return _json_err(str(exc), 400)
            request.app.state.audit.append(
                "dashboard.agent_token_update", actor="admin",
                token_id=token_id, name=rec["name"],
                old_machines=old["machines"],
                new_machines=rec["machines"],
                old_tool_groups=old["tool_groups"],
                new_tool_groups=rec["tool_groups"], ok=True)
            return _json_ok({"ok": True, "record": rec})
        if action == "enable":
            ok = auth.set_agent_token_enabled(token_id, True)
        elif action == "disable":
            ok = auth.set_agent_token_enabled(token_id, False)
        elif action == "delete":
            ok = auth.delete_agent_token(token_id)
        else:
            return _json_err("Hanh dong khong hop le", 400)
        return _json_ok({"ok": ok})

    # ----- OAuth client cho Gemini/MCP client chuẩn (1.3.0) -----
    async def oauth_client_list(request):
        err = _need_auth(request)
        if err:
            return err
        oauth = request.app.state.oauth
        return _json_ok({
            "clients": oauth.list_clients(),
            "public_base_url": oauth.get_public_base_url(),
            "mcp_url": oauth.mcp_url(),
            "authorize_url": oauth.get_public_base_url() + "/oauth/authorize",
            "token_url": oauth.get_public_base_url() + "/oauth/token",
            "metadata_url": oauth.get_public_base_url() +
                            "/.well-known/oauth-authorization-server",
        })

    async def oauth_client_create(request):
        """Tạo OAuth client đăng ký tay (confidential): admin đặt tên,
        máy + nhóm tool, redirect URI. Secret chỉ hiện 1 lần này."""
        err = _need_auth_post(request)
        if err:
            return err
        try:
            body = await request.json()
        except Exception:
            return _json_err("Yeu cau khong hop le", 400)
        name = str(body.get("name", "gemini"))
        machines = body.get("machines", [])
        groups = body.get("tool_groups", ["read"])
        redirect_uris = body.get("redirect_uris", [])
        auth_method = str(body.get("token_endpoint_auth_method",
                                   "client_secret_post"))
        if not isinstance(machines, list) or not isinstance(groups, list) \
                or not isinstance(redirect_uris, list):
            return _json_err("machines, tool_groups, redirect_uris phai la danh sach", 400)
        try:
            rec, secret = request.app.state.oauth.create_client(
                name, machines, groups, [str(u) for u in redirect_uris],
                auth_method=auth_method)
        except ValueError as exc:
            return _json_err(str(exc), 400)
        request.app.state.audit.append("dashboard.oauth_client_create",
                                       actor="admin", name=name, ok=True)
        return _json_ok({"ok": True, "client_id": rec["client_id"],
                         "client_secret": secret, "record": rec})

    async def oauth_client_action(request):
        err = _need_auth_post(request)
        if err:
            return err
        client_id = request.path_params["client_id"]
        action = request.path_params["action"]
        oauth = request.app.state.oauth
        if action == "update":
            # 1.3.1: sua ten/may/nhom tool/redirect, giu nguyen secret;
            # token dang song duoc cap nhat quyen ngay (xem oauth.py).
            try:
                body = await request.json()
            except Exception:
                return _json_err("Yeu cau khong hop le", 400)
            old = next((c for c in oauth.list_clients()
                        if c["client_id"] == client_id), None)
            if old is None:
                return _json_err("Khong tim thay OAuth client", 404)
            try:
                result = oauth.update_client(
                    client_id, name=body.get("name"),
                    machines=body.get("machines"),
                    tool_groups=body.get("tool_groups"),
                    redirect_uris=body.get("redirect_uris"))
            except ValueError as exc:
                return _json_err(str(exc), 400)
            rec, tokens_updated = result
            request.app.state.audit.append(
                "dashboard.oauth_client_update", actor="admin",
                client_id=client_id, name=rec["name"],
                old_machines=old["machines"],
                new_machines=rec["machines"],
                old_tool_groups=old["tool_groups"],
                new_tool_groups=rec["tool_groups"],
                tokens_updated=tokens_updated, ok=True)
            return _json_ok({"ok": True, "record": rec,
                             "tokens_updated": tokens_updated})
        if action == "enable":
            ok = oauth.set_client_enabled(client_id, True)
            return _json_ok({"ok": ok})
        if action == "disable":
            ok = oauth.set_client_enabled(client_id, False)
            return _json_ok({"ok": ok})
        if action == "delete":
            ok = oauth.delete_client(client_id)
            request.app.state.audit.append("dashboard.oauth_client_delete",
                                           actor="admin", client_id=client_id, ok=ok)
            return _json_ok({"ok": ok})
        if action == "rotate-secret":
            secret = oauth.rotate_client_secret(client_id)
            if secret is None:
                return _json_err("Client public hoac khong ton tai", 400)
            request.app.state.audit.append("dashboard.oauth_client_rotate",
                                           actor="admin", client_id=client_id, ok=True)
            return _json_ok({"ok": True, "client_secret": secret})
        return _json_err("Hanh dong khong hop le", 400)

    async def oauth_settings_get(request):
        err = _need_auth(request)
        if err:
            return err
        oauth = request.app.state.oauth
        return _json_ok({"public_base_url": oauth.get_public_base_url(),
                         "mcp_url": oauth.mcp_url()})

    async def oauth_settings_set(request):
        """Đổi URL công khai của server (dùng cho metadata OAuth + kiểm
        tra audience). Chỉ nhận https://host[:port]."""
        err = _need_auth_post(request)
        if err:
            return err
        try:
            body = await request.json()
        except Exception:
            return _json_err("Yeu cau khong hop le", 400)
        try:
            url = request.app.state.oauth.set_public_base_url(
                str(body.get("public_base_url", "")))
        except ValueError as exc:
            return _json_err(str(exc), 400)
        request.app.state.audit.append("dashboard.oauth_settings",
                                       actor="admin", public_base_url=url, ok=True)
        return _json_ok({"ok": True, "public_base_url": url,
                         "mcp_url": request.app.state.oauth.mcp_url()})

    async def audit_list(request):
        err = _need_auth(request)
        if err:
            return err
        try:
            limit = int(request.query_params.get("limit", "200"))
        except ValueError:
            limit = 200
        return _json_ok({"entries": request.app.state.audit.read_last(max(1, min(limit, 500)))})

    async def latency(request):
        """1.4.0: latency metrics Server (transport/total + chặng agent
        báo). ?machine_id=&limit="""
        err = _need_auth(request)
        if err:
            return err
        try:
            limit = int(request.query_params.get("limit", "50"))
        except ValueError:
            limit = 50
        store = getattr(request.app.state, "latency", None)
        if store is None:
            return _json_ok({"count": 0, "stages": {}, "recent": []})
        return _json_ok(store.summary(
            machine_id=request.query_params.get("machine_id") or None,
            limit=limit))

    async def enroll(request):
        """Máy mới enroll để đổi lấy credential bền vững.
        Public (không cần session) nhưng bị giới hạn tốc độ theo IP.
        Trả {machine_id, secret} — secret chỉ hiện 1 lần này.

        1.3.2: mã đăng ký KHÔNG còn bắt buộc. Không gửi
        `enrollment_token` (hoặc gửi rỗng) thì máy enroll thẳng vào
        trạng thái pending chờ quản trị viên duyệt — duyệt mới là
        cổng kiểm soát, máy pending không gọi được machine_call.
        Client cũ vẫn gửi mã thì mã phải hợp lệ và bị tiêu thụ 1 lần
        như trước; mã sai/hết hạn/đã dùng -> 401 (không âm thầm cho
        qua thành enroll không mã).

        1.2.2 (R1): giới hạn số máy pending cùng lúc (mặc định 20) và
        rate-limit cả enroll THÀNH CÔNG theo IP (xem
        MAX_ENROLL_SUCCESS_PER_HOUR trong app.py) để không ai đăng ký
        ồ ạt máy giả — 2 giới hạn này là hàng rào chính khi không mã."""
        st = request.app.state
        client_ip = real_client_ip(request)
        if st.enroll_limiter.is_blocked(client_ip):
            return _json_err("Qua nhieu lan thu, thu lai sau", 429)
        try:
            body = await request.json()
        except Exception:
            return _json_err("Yeu cau khong hop le", 400)
        if not isinstance(body, dict):
            return _json_err("Yeu cau khong hop le", 400)
        token = str(body.get("enrollment_token") or "").strip()
        name = str(body.get("machine_name") or "")
        version = str(body.get("version") or "")
        codeless = not token
        if token:
            # Client cũ gửi mã: mã phải đúng và bị tiêu thụ như trước.
            rec = st.auth.consume_enrollment_token(token)
            if rec is None:
                st.enroll_limiter.record_failure(client_ip)
                st.audit.append("enroll.failed", actor="enroll", ok=False,
                                client_ip=client_ip, machine_name=name,
                                codeless=False,
                                error_code="INVALID_ENROLLMENT_TOKEN")
                return _json_err("Ma dang ky khong hop le, het han hoac da dung", 401)
        # Vẫn chặn nếu đã quá nhiều máy pending hoặc IP này enroll
        # thành công quá nhiều trong giờ qua.
        max_pending = st.auth.get_max_pending_machines()
        if st.registry.pending_count() >= max_pending:
            st.audit.append("enroll.failed", actor="enroll", ok=False,
                            client_ip=client_ip, machine_name=name,
                            codeless=codeless, error_code="PENDING_LIMIT")
            return _json_err(
                f"Da co {max_pending} may dang cho duyet, hay duyet hoac xoa bot truoc khi enroll may moi",
                429)
        success_limiter = getattr(st, "enroll_success_limiter", None)
        if success_limiter is not None and not success_limiter.allow(client_ip):
            st.audit.append("enroll.failed", actor="enroll", ok=False,
                            client_ip=client_ip, machine_name=name,
                            codeless=codeless, error_code="RATE_LIMITED")
            return _json_err("IP nay da enroll qua nhieu may trong gio qua, thu lai sau",
                             429)
        machine_id, secret = make_machine_credential()
        st.registry.enroll(name or machine_id, version, secret, machine_id,
                           last_ip=client_ip)
        duplicate = name and name.lower() in [
            n.lower() for n in st.registry.duplicate_names()]
        st.audit.append("enroll.ok", actor="enroll", machine_id=machine_id,
                        machine_name=name, client_ip=client_ip,
                        codeless=codeless, ok=True)
        return _json_ok({"ok": True, "machine_id": machine_id, "secret": secret,
                         "status": "pending", "codeless": codeless,
                         "duplicate_name": bool(duplicate),
                         "note": "May dang o trang thai cho duyet. Quan tri vien duyet tren dashboard thi moi dieu khien duoc."
                         + (" CANH BAO: da co may khac cung ten nay, kiem tra ky truoc khi duyet."
                            if duplicate else "")})

    # ----- Nấc 1 (§1.2): Tab Cấu hình -----
    async def config(request):
        err = _need_auth(request)
        if err:
            return err
        st = request.app.state
        machines = st.registry.list_public()
        return _json_ok({
            "version": st.version,
            "host": getattr(st, "server_host", "127.0.0.1"),
            "port": getattr(st, "server_port", 8443),
            "data_dir": getattr(st, "data_dir", ""),
            "uptime_seconds": int(time.time() - st.started_at),
            "started_at": int(st.started_at),
            "machines_total": len(machines),
            "machines_online": sum(1 for m in machines if m["online"]),
            "machines_pending": sum(1 for m in machines if m["status"] == "pending"),
            "agent_tokens_total": len(st.auth.list_agent_tokens()),
            "oauth_clients_total": len(st.oauth.list_clients()),
            "public_base_url": st.oauth.get_public_base_url(),
            "enrollment_ttl_seconds": st.auth.get_enrollment_ttl(),
            "max_pending_machines": st.auth.get_max_pending_machines(),
            "admin_password_set": st.auth.admin_password_set(),
        })

    async def config_change_password(request):
        err = _need_auth_post(request)
        if err:
            return err
        try:
            body = await request.json()
        except Exception:
            return _json_err("Yeu cau khong hop le", 400)
        st = request.app.state
        current = str(body.get("current_password", ""))
        new = str(body.get("new_password", ""))
        if not st.auth.verify_admin_password(current):
            st.audit.append("dashboard.config_password", actor="admin",
                            ok=False, error_code="WRONG_PASSWORD")
            return _json_err("Mat khau hien tai khong dung", 401)
        try:
            st.auth.set_admin_password(new)
        except ValueError as exc:
            return _json_err(str(exc), 400)
        st.audit.append("dashboard.config_password", actor="admin", ok=True)
        return _json_ok({"ok": True})

    async def config_max_pending(request):
        """Đổi giới hạn số máy pending tối đa cùng lúc (1.2.2, R1)."""
        err = _need_auth_post(request)
        if err:
            return err
        try:
            body = await request.json()
        except Exception:
            return _json_err("Yeu cau khong hop le", 400)
        st = request.app.state
        try:
            count = int(body.get("max_pending_machines"))
        except (TypeError, ValueError):
            return _json_err("max_pending_machines phai la so nguyen", 400)
        try:
            st.auth.set_max_pending_machines(count)
        except ValueError as exc:
            return _json_err(str(exc), 400)
        st.audit.append("dashboard.config_max_pending", actor="admin",
                        max_pending_machines=st.auth.get_max_pending_machines(),
                        ok=True)
        return _json_ok({"ok": True,
                         "max_pending_machines": st.auth.get_max_pending_machines()})

    async def config_enrollment_ttl(request):
        err = _need_auth_post(request)
        if err:
            return err
        try:
            body = await request.json()
        except Exception:
            return _json_err("Yeu cau khong hop le", 400)
        st = request.app.state
        try:
            seconds = int(body.get("seconds"))
        except (TypeError, ValueError):
            return _json_err("seconds phai la so nguyen", 400)
        try:
            st.auth.set_enrollment_ttl(seconds)
        except ValueError as exc:
            return _json_err(str(exc), 400)
        st.audit.append("dashboard.config_enrollment_ttl", actor="admin",
                        enrollment_ttl_seconds=st.auth.get_enrollment_ttl(), ok=True)
        return _json_ok({"ok": True,
                         "enrollment_ttl_seconds": st.auth.get_enrollment_ttl()})

    async def backup_registry(request):
        """Tải file registry.json (sao lưu danh sách máy, port từ live 1.2.3)."""
        err = _need_auth(request)
        if err:
            return err
        st = request.app.state
        path = os.path.join(str(st.data_dir), "registry.json")
        st.audit.append("dashboard.backup_registry", actor="admin", ok=True)
        return FileResponse(path, media_type="application/json",
                            filename="registry.json")

    # ----- Quản lý Server (port từ live 1.2.3) -----
    async def server_registry_restore(request):
        """Khôi phục registry từ file sao lưu (multipart, field file).
        Validate kỹ trước; sao lưu registry hiện tại ra
        registry.json.bak-<timestamp> rồi mới thay."""
        err = _need_auth_post(request)
        if err:
            return err
        st = request.app.state
        try:
            form = await request.form()
        except Exception:
            return _json_err("Yeu cau khong hop le (can multipart/form-data)", 400)
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            return _json_err("Thieu file registry.json", 400)
        try:
            raw = await upload.read()
        except Exception:
            return _json_err("Khong doc duoc file", 400)
        try:
            data = json.loads(raw.decode("utf-8-sig"))
        except Exception:
            return _json_err("File khong phai JSON hop le", 400)
        ok, info = validate_registry_data(data)
        if not ok:
            return _json_err(info, 400)
        machines = unwrap_registry_data(data)
        data_dir = str(st.data_dir)
        ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        backup_name = f"registry.json.bak-{ts}"
        backup_path = os.path.join(data_dir, backup_name)
        cur_path = os.path.join(data_dir, "registry.json")
        try:
            shutil.copyfile(cur_path, backup_path)
        except Exception as exc:
            return _json_err(f"Khong sao luu duoc registry hien tai: {exc}", 500)
        count = st.registry.restore(machines)
        st.audit.append("dashboard.registry_restore", actor="admin",
                        restored_count=count, backup_file=backup_name, ok=True)
        return _json_ok({"ok": True, "restored_count": count,
                         "backup_file": backup_name})

    async def server_restart(request):
        """Khởi động lại Server: ghi script restart rồi chạy detached,
        trả ngay (không chờ trong request)."""
        err = _need_auth_post(request)
        if err:
            return err
        st = request.app.state
        try:
            script = schedule_server_restart(
                str(st.data_dir),
                host=getattr(st, "server_host", "127.0.0.1"),
                port=getattr(st, "server_port", 8443))
        except Exception as exc:
            return _json_err(f"Khong len lich khoi dong lai duoc: {exc}", 500)
        st.audit.append("dashboard.server_restart", actor="admin",
                        script=os.path.basename(script), ok=True)
        return _json_ok({"ok": True, "restarting": True})

    async def server_logs(request):
        """Xem đuôi log Server (?lines=N, mặc định 200, tối đa 1000)."""
        err = _need_auth(request)
        if err:
            return err
        st = request.app.state
        try:
            n = int(request.query_params.get("lines", "200"))
        except (TypeError, ValueError):
            n = 200
        n = max(1, min(n, MAX_LOG_LINES))
        root = server_root(str(st.data_dir))
        candidates = [os.path.join(root, "server.log"),
                      os.path.join(str(st.data_dir), "server.log")]
        path = next((p for p in candidates if os.path.exists(p)),
                    candidates[0])
        lines, total, exists = tail_log(path, n)
        return _json_ok({"lines": lines, "total_lines": total,
                         "path": path, "exists": exists,
                         "version": st.version})

    # ----- Snapshot + rollback toàn bộ Server (Phase 1, ship 1.4.0) -----
    async def snapshots_list(request):
        err = _need_auth(request)
        if err:
            return err
        st = request.app.state
        return _json_ok({"snapshots": st.snapshots.list(),
                         "snapshots_dir": str(st.snapshots.snapshots_dir)})

    async def snapshots_create(request):
        err = _need_auth_post(request)
        if err:
            return err
        st = request.app.state
        try:
            body = await request.json()
        except Exception:
            body = {}
        from .snapshots import SnapshotError
        try:
            created = st.snapshots.create(name=str(body.get("name", "")))
        except SnapshotError as exc:
            return _json_err(str(exc), 400)
        except Exception as exc:
            return _json_err("Khong tao duoc snapshot: %s" % exc, 500)
        return _json_ok({"ok": True, "snapshot": created})

    async def snapshot_detail(request):
        err = _need_auth(request)
        if err:
            return err
        st = request.app.state
        from .snapshots import SnapshotError
        try:
            return _json_ok({"snapshot": st.snapshots.describe(
                request.path_params["snapshot_id"])})
        except SnapshotError as exc:
            return _json_err(str(exc), 404)

    async def snapshot_export(request):
        err = _need_auth(request)
        if err:
            return err
        st = request.app.state
        from .snapshots import SnapshotError
        snapshot_id = request.path_params["snapshot_id"]
        try:
            zip_path = st.snapshots.export_zip(snapshot_id)
        except SnapshotError as exc:
            return _json_err(str(exc), 400)
        return FileResponse(str(zip_path), media_type="application/zip",
                            filename="%s.zip" % snapshot_id)

    async def snapshot_restore(request):
        """Restore snapshot: validate fail-closed, tự tạo pre-restore
        snapshot, worker ngoài tiến trình dừng Server, thay code+data,
        chạy lại + health check, health fail thì tự rollback."""
        err = _need_auth_post(request)
        if err:
            return err
        st = request.app.state
        try:
            body = await request.json()
        except Exception:
            body = {}
        if body.get("confirm") is not True:
            return _json_err("Can confirm:true de restore snapshot", 400)
        from .snapshots import SnapshotError
        try:
            result = st.snapshots.schedule_restore(
                request.path_params["snapshot_id"],
                confirm_id=str(body.get("confirm_id", "")))
        except SnapshotError as exc:
            st.audit.append("snapshot.restore_rejected", actor="admin",
                            snapshot=request.path_params["snapshot_id"],
                            ok=False, error=str(exc))
            return _json_err(str(exc), 400)
        except Exception as exc:
            return _json_err("Khong len lich restore duoc: %s" % exc, 500)
        return _json_ok(result)

    async def snapshot_delete(request):
        err = _need_auth_post(request)
        if err:
            return err
        st = request.app.state
        try:
            body = await request.json()
        except Exception:
            body = {}
        from .snapshots import SnapshotError
        try:
            return _json_ok(st.snapshots.delete(
                request.path_params["snapshot_id"],
                confirm_id=str(body.get("confirm_id", ""))))
        except SnapshotError as exc:
            return _json_err(str(exc), 400)

    # ----- Nấc 2 (§2.3): API scope máy -----
    async def machine_scope_get(request):
        err = _need_auth(request)
        if err:
            return err
        machine_id = request.path_params["machine_id"]
        rec = request.app.state.registry.get(machine_id)
        if rec is None:
            return _json_err("Khong tim thay may", 404)
        reported = list(rec.get("reported_tools") or [])
        desired = rec.get("desired_scope")
        return _json_ok({
            "machine_id": machine_id,
            "reported_tools": reported,
            "reported_at": rec.get("last_seen_scope_at", 0),
            "desired_scope": desired,
            "effective_scope": desired if desired is not None else reported,
        })

    async def machine_scope_set(request):
        err = _need_auth_post(request)
        if err:
            return err
        machine_id = request.path_params["machine_id"]
        try:
            body = await request.json()
        except Exception:
            return _json_err("Yeu cau khong hop le", 400)
        if "desired_scope" not in body:
            return _json_err("Thieu desired_scope", 400)
        st = request.app.state
        try:
            ok = st.registry.set_desired_scope(machine_id, body.get("desired_scope"))
        except ValueError as exc:
            return _json_err(str(exc), 400)
        if not ok:
            return _json_err("Khong tim thay may", 404)
        sent = await st.hub.send_apply_scope(machine_id, body.get("desired_scope"))
        st.audit.append("dashboard.machine_set_scope", actor="admin",
                        machine_id=machine_id, sent=sent, ok=True)
        return _json_ok({"ok": True, "sent": sent,
                         "machine": st.registry.public(st.registry.get(machine_id))})

    # ----- Nâng cấp + khởi động lại máy (§4.2, §4.5) -----
    async def machine_upgrade(request):
        from .mcp_endpoint import apply_upgrade_target
        err = _need_auth_post(request)
        if err:
            return err
        machine_id = request.path_params["machine_id"]
        try:
            body = await request.json()
        except Exception:
            body = {}
        # 1.2.2 (R6): đẩy bản mới là hành động nguy hiểm (máy tự tải
        # zip về và chạy mã với quyền SYSTEM) nên bắt buộc admin xác
        # nhận tay: body phải có "confirm": true. Token MCP không được
        # đẩy nâng cấp (đã gỡ khỏi MCP endpoint).
        if not (body or {}).get("confirm"):
            return _json_err(
                "Day ban moi can xac nhan tay: gui them \"confirm\": true "
                "(dashboard se hoi lai truoc khi day)", 400)
        st = request.app.state
        # 1.4.1: {"cancel": true} huy target dang cho, dung crash loop.
        target = ("cancel" if (body or {}).get("cancel")
                  else (body or {}).get("target_version") or None)
        ok, res = await apply_upgrade_target(
            st.registry, st.hub, st.packages, machine_id, target)
        if not ok:
            status = 404 if res["error"] in ("MACHINE_NOT_FOUND", "PACKAGE_NOT_FOUND") else 400
            return _json_err(f"{res['error']}: {res['message']}", status)
        st.audit.append("dashboard.machine_upgrade", actor="admin",
                        machine_id=machine_id,
                        target_version=res["target_version"],
                        sent=res["sent"], ok=True)
        # 1.4.2 platform guard: PLATFORM_MISMATCH / INTEGRATED_STACK
        # tra 400 o tren; thanh cong kem platform/cancelled cho UI.
        return _json_ok({"ok": True, "target_version": res["target_version"],
                         "sent": res["sent"],
                         "cancelled": bool(res.get("cancelled")),
                         "platform": res.get("platform")})

    async def machine_restart(request):
        err = _need_auth_post(request)
        if err:
            return err
        machine_id = request.path_params["machine_id"]
        try:
            body = await request.json()
        except Exception:
            body = {}
        try:
            delay = int((body or {}).get("delay_seconds", 60))
        except (TypeError, ValueError):
            return _json_err("delay_seconds phai la so nguyen", 400)
        if not 0 <= delay <= 3600:
            return _json_err("delay_seconds phai tu 0 den 3600", 400)
        st = request.app.state
        if st.registry.get(machine_id) is None:
            return _json_err("Khong tim thay may", 404)
        sent = await st.hub.send_restart(machine_id, delay)
        st.audit.append("dashboard.machine_restart", actor="admin",
                        machine_id=machine_id, delay_seconds=delay,
                        sent=sent, ok=True)
        return _json_ok({"ok": True, "sent": sent})

    # ----- Kho gói client (§4.4) -----
    async def packages_list(request):
        err = _need_auth(request)
        if err:
            return err
        return _json_ok({"packages": request.app.state.packages.list()})

    async def packages_upload(request):
        err = _need_auth_post(request)
        if err:
            return err
        st = request.app.state
        try:
            form = await request.form()
        except Exception:
            return _json_err("Yeu cau khong hop le (can multipart/form-data)", 400)
        version = str(form.get("version", "") or "").strip()
        note = str(form.get("note", "") or "")
        requires_restart = str(form.get("requires_restart", "false")).lower() in (
            "true", "1", "yes")
        upload = form.get("file")
        if not version:
            return _json_err("Thieu version", 400)
        if upload is None or not hasattr(upload, "read"):
            return _json_err("Thieu file zip", 400)
        filename = str(getattr(upload, "filename", "") or "")
        if (".." in filename or "/" in filename or "\\" in filename
                or not filename):
            return _json_err("Ten file khong hop le", 400)
        if not filename.lower().endswith(".zip"):
            return _json_err("File goi phai la .zip", 400)
        packages_dir = st.packages.packages_dir
        packages_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = packages_dir / (filename + ".tmp")
        sha = hashlib.sha256()
        size = 0
        try:
            with open(tmp_path, "wb") as f:
                while True:
                    chunk = await upload.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_PACKAGE_BYTES:
                        raise ValueError("File vuot qua 200MB")
                    sha.update(chunk)
                    f.write(chunk)
        except ValueError as exc:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            return _json_err(str(exc), 413)
        except Exception:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            return _json_err("Khong doc duoc file upload", 400)
        dest = packages_dir / filename
        os.replace(tmp_path, dest)
        sha_hex = sha.hexdigest()
        # 1.2.2 (R6): ký gói bằng Ed25519. Client verify chữ ký bằng
        # khóa công khai (GET /api/packages/signing-key) trước khi áp
        # dụng. Gói không có chữ ký (upload từ bản cũ) vẫn lưu được
        # nhưng client 2.2.1 sẽ từ chối.
        signature = ""
        signer = getattr(st, "signer", None)
        if signer is not None:
            try:
                signature = signer.sign(version, sha_hex)
            except Exception:
                signature = ""
        record = {
            "version": version,
            "filename": filename,
            "sha256": sha_hex,
            "size": size,
            "requires_restart": requires_restart,
            "created_at": int(time.time()),
            "note": note,
            "signature": signature,
        }
        st.packages.add(record)
        st.audit.append("dashboard.package_upload", actor="admin",
                        version=version, size=size, ok=True)
        return _json_ok({"ok": True, "package": record})

    async def packages_delete(request):
        err = _need_auth_post(request)
        if err:
            return err
        version = request.path_params["version"]
        st = request.app.state
        if st.registry.machines_with_target(version):
            return _json_err(
                "Goi dang la target_version cua 1 may, khong xoa duoc", 409)
        if not st.packages.delete(version):
            return _json_err("Khong tim thay goi", 404)
        st.audit.append("dashboard.package_delete", actor="admin",
                        version=version, ok=True)
        return _json_ok({"ok": True})

    async def packages_download(request):
        """Tải gói client. KHÔNG cần session dashboard; xác thực bằng
        credential máy: Authorization: Bearer <machine_id>.<secret>."""
        st = request.app.state
        version = request.path_params["version"]
        auth_header = request.headers.get("authorization", "")
        machine_id, secret = "", ""
        if auth_header.lower().startswith("bearer "):
            bearer = auth_header[7:].strip()
            if "." in bearer:
                machine_id, secret = bearer.split(".", 1)
        rec = st.registry.verify_machine(machine_id, secret) if machine_id else None
        if rec is None:
            st.audit.append("package.download", machine_id=machine_id,
                            version=version, ok=False,
                            error_code="BAD_MACHINE_CREDENTIAL")
            return _json_err("Credential may khong hop le", 401)
        path = st.packages.file_path(version)
        if path is None or not path.exists():
            st.audit.append("package.download", machine_id=machine_id,
                            version=version, ok=False, error_code="PACKAGE_NOT_FOUND")
            return _json_err("Khong tim thay goi", 404)
        st.audit.append("package.download", machine_id=machine_id,
                        version=version, ok=True)
        # 1.2.2: kèm chữ ký Ed25519 trong header để client verify
        # (chữ ký cũng đi kèm message upgrade_available).
        rec_pkg = st.packages.get(version) or {}
        resp = FileResponse(str(path), media_type="application/zip",
                            filename=path.name)
        if rec_pkg.get("signature"):
            resp.headers["X-Mango-Signature"] = rec_pkg["signature"]
        return resp

    # ----- Trang Tải về: file cài đặt (APK, gói client, Setup .exe,
    # file Server) — chỉ phiên dashboard quản trị (port từ live 1.2.3) -----
    async def downloads(request):
        """Tóm tắt file cài đặt cho trang Tải về: APK mới nhất + gói
        client Windows (.zip) mới nhất trong kho gói nâng cấp, và toàn
        bộ file cài đặt tay trong kho installers."""
        err = _need_auth(request)
        if err:
            return err
        st = request.app.state
        pkgs = st.packages.list()

        def _dl(pkg):
            return {"version": pkg.get("version"),
                    "filename": pkg.get("filename"),
                    "size": pkg.get("size"),
                    "sha256": pkg.get("sha256"),
                    "requires_restart": bool(pkg.get("requires_restart", False)),
                    "note": pkg.get("note", ""),
                    "download_url": f"/api/packages/{pkg.get('version')}/download"}

        from .packages import package_platform
        apks = [p for p in pkgs
                if str(p.get("filename", "")).lower().endswith(".apk")]
        # Loc theo nen tang that (1.4.2 guard): zip Linux/macOS khong
        # duoc hien thanh "goi Windows" chi vi no moi nhat trong kho.
        by_platform = {}
        for platform in ("windows", "linux", "macos"):
            matches = [p for p in pkgs
                       if package_platform(p) == platform
                       and str(p.get("filename", "")).lower().endswith(".zip")]
            by_platform[platform] = _dl(matches[-1]) if matches else None
        installers = [{
            "name": rec.get("name"),
            "kind": rec.get("kind", "other"),
            "size": rec.get("size"),
            "sha256": rec.get("sha256"),
            "created_at": rec.get("created_at"),
            "note": rec.get("note", ""),
            "download_url": f"/api/installers/{rec.get('name')}/download",
        } for rec in st.installers.list()]
        return _json_ok({
            "android": _dl(apks[-1]) if apks else None,
            "windows_package": by_platform["windows"],
            "linux_package": by_platform["linux"],
            "macos_package": by_platform["macos"],
            "installers": installers,
        })

    async def installers_list(request):
        err = _need_auth(request)
        if err:
            return err
        return _json_ok({"installers": request.app.state.installers.list()})

    async def installers_upload(request):
        err = _need_auth_post(request)
        if err:
            return err
        st = request.app.state
        try:
            form = await request.form()
        except Exception:
            return _json_err("Yeu cau khong hop le (can multipart/form-data)", 400)
        kind = str(form.get("kind", "other") or "other").strip().lower()
        if kind not in ("client", "client-linux", "client-macos",
                        "server", "other"):
            kind = "other"
        note = str(form.get("note", "") or "")
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            return _json_err("Thieu file cai dat (.exe, .zip, .apk, .tar.gz, .tgz, .sh hoac .deb)", 400)
        filename = str(getattr(upload, "filename", "") or "")
        if (".." in filename or "/" in filename or "\\" in filename
                or not filename):
            return _json_err("Ten file khong hop le", 400)
        if not filename.lower().endswith(
                (".exe", ".zip", ".apk", ".tar.gz", ".tgz", ".sh", ".deb")):
            return _json_err(
                "File cai dat phai la .exe, .zip, .apk, .tar.gz, .tgz, "
                ".sh hoac .deb", 400)
        installers_dir = st.installers.installers_dir
        installers_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = installers_dir / (filename + ".tmp")
        sha = hashlib.sha256()
        size = 0
        try:
            with open(tmp_path, "wb") as f:
                while True:
                    chunk = await upload.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_PACKAGE_BYTES:
                        raise ValueError("File vuot qua 200MB")
                    sha.update(chunk)
                    f.write(chunk)
        except ValueError as exc:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            return _json_err(str(exc), 413)
        except Exception:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            return _json_err("Khong doc duoc file upload", 400)
        dest = installers_dir / filename
        os.replace(tmp_path, dest)
        record = {
            "name": filename,
            "kind": kind,
            "size": size,
            "sha256": sha.hexdigest(),
            "created_at": int(time.time()),
            "note": note,
        }
        st.installers.add(record)
        st.audit.append("dashboard.installer_upload", actor="admin",
                        name=filename, kind=kind, size=size, ok=True)
        return _json_ok({"ok": True, "installer": record})

    async def installers_delete(request):
        err = _need_auth_post(request)
        if err:
            return err
        name = request.path_params["name"]
        st = request.app.state
        if not st.installers.delete(name):
            return _json_err("Khong tim thay file", 404)
        st.audit.append("dashboard.installer_delete", actor="admin",
                        name=name, ok=True)
        return _json_ok({"ok": True})

    async def installers_download(request):
        """Tải file cài đặt từ trình duyệt. Chỉ phiên dashboard quản
        trị (cookie ms_session); không dùng credential máy."""
        st = request.app.state
        name = request.path_params["name"]
        if not st.sessions.valid(_session_id(request)):
            return _json_err("Dang nhap bang mat khau quan tri truoc", 401)
        if ".." in name or "/" in name or "\\" in name:
            return _json_err("Ten file khong hop le", 400)
        path = st.installers.file_path(name)
        if path is None or not path.exists():
            return _json_err("Khong tim thay file", 404)
        st.audit.append("installer.download", actor="admin", name=name,
                        ok=True)
        if name.lower().endswith(".apk"):
            media = "application/vnd.android.package-archive"
        elif name.lower().endswith(".zip"):
            media = "application/zip"
        elif name.lower().endswith((".tar.gz", ".tgz")):
            media = "application/gzip"
        elif name.lower().endswith(".deb"):
            media = "application/vnd.debian.binary-package"
        elif name.lower().endswith(".sh"):
            media = "application/x-sh"
        else:
            media = "application/octet-stream"
        return FileResponse(str(path), media_type=media,
                            filename=path.name)

    async def signing_key(request):
        """Khóa công khai Ed25519 để client verify gói nâng cấp (public,
        không cần xác thực — chỉ là khóa công khai)."""
        signer = getattr(request.app.state, "signer", None)
        if signer is None:
            return _json_err("Server chua cau hinh ky goi", 503)
        return _json_ok({"ok": True,
                         "public_key_pem": signer.public_key_pem()})

    async def rotate_secret_self(request):
        """Máy tự xoay secret của mình (1.2.2, R3).

        Xác thực bằng credential máy hiện tại
        (Authorization: Bearer <machine_id>.<secret> — chấp nhận cả
        secret cũ trong grace 24h). Server tạo secret mới, xoay (secret
        cũ còn hiệu lực 24h), trả secret mới 1 lần. Client lưu secret
        mới (mã hóa DPAPI) rồi nối lại; khi nối lại bằng secret mới,
        server tự hoàn tất việc xoay.
        Dùng khi: admin bấm xoay trên dashboard (client nhận cờ
        rotation_required qua heartbeat/welcome) hoặc secret đã quá
        90 ngày (client tự xoay định kỳ)."""
        st = request.app.state
        auth_header = request.headers.get("authorization", "")
        machine_id, secret = "", ""
        if auth_header.lower().startswith("bearer "):
            bearer = auth_header[7:].strip()
            if "." in bearer:
                machine_id, secret = bearer.split(".", 1)
        rec, _via_previous = (st.registry.verify_machine_grace(machine_id, secret)
                              if machine_id else (None, False))
        if rec is None:
            st.audit.append("machine.rotate_secret", machine_id=machine_id,
                            ok=False, error_code="BAD_MACHINE_CREDENTIAL")
            return _json_err("Credential may khong hop le", 401)
        _, new_secret = make_machine_credential()
        st.registry.rotate_secret(machine_id, new_secret)
        st.audit.append("machine.rotate_secret", machine_id=machine_id, ok=True)
        return _json_ok({"ok": True, "machine_id": machine_id,
                         "secret": new_secret,
                         "note": "Secret cu con hieu luc 24h. Luu secret moi (ma hoa) roi noi lai bang secret moi."})

    return {
        "login": login, "logout": logout, "status": status,
        "machines": machines, "machine_action": machine_action,
        "overview": overview, "scan_now": scan_now,
        "machine_call": machine_call, "machine_admin": machine_admin,
        "enrollment_list": enrollment_list, "enrollment_create": enrollment_create,
        "enrollment_revoke": enrollment_revoke,
        "agent_token_list": agent_token_list, "agent_token_create": agent_token_create,
        "agent_token_action": agent_token_action, "audit_list": audit_list,
        "oauth_client_list": oauth_client_list,
        "oauth_client_create": oauth_client_create,
        "oauth_client_action": oauth_client_action,
        "oauth_settings_get": oauth_settings_get,
        "oauth_settings_set": oauth_settings_set, "latency": latency,
        "enroll": enroll,
        "backup_registry": backup_registry,
        "server_registry_restore": server_registry_restore,
        "server_restart": server_restart, "server_logs": server_logs,
        "snapshots_list": snapshots_list, "snapshots_create": snapshots_create,
        "snapshot_detail": snapshot_detail, "snapshot_export": snapshot_export,
        "snapshot_restore": snapshot_restore, "snapshot_delete": snapshot_delete,
        "downloads": downloads,
        "installers_list": installers_list, "installers_upload": installers_upload,
        "installers_delete": installers_delete,
        "installers_download": installers_download,
        "signing_key": signing_key, "rotate_secret_self": rotate_secret_self,
        "config": config, "config_change_password": config_change_password,
        "config_enrollment_ttl": config_enrollment_ttl,
        "config_max_pending": config_max_pending,
        "machine_scope_get": machine_scope_get,
        "machine_scope_set": machine_scope_set,
        "machine_upgrade": machine_upgrade, "machine_restart": machine_restart,
        "packages_list": packages_list, "packages_upload": packages_upload,
        "packages_delete": packages_delete, "packages_download": packages_download,
    }


DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mango Server — Quản lý máy</title>
<link rel="icon" type="image/png" href="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAFtElEQVR42qVWS4wcVxU959anqz/T3eP5uU3mg0NAcSSkBKIoi3iJBAIBikQWUXZI7FhEyi6wYcE2q6AsISvEIkIEmUU+RihSEJEhSkB2sCzjsUyPpyc9/Z2uqvfeZVHV3dUzbQtEqxdPVfXuve+8c889bGw+hf/nRyWouvSdApT/PWQhGAFAl4TX2Wt52P6H5KDSA4yFVYDgA3fJf131NAQJ0qU03dSdW0W1DKf5WU4d7QEJuBTp/DnhEtXUlbfc+nfX1l95VkUAB+WDTu9nV3EWuyW4CVyMyq584Yeb/pcvlPbqh69/5NrHfjNS+0CI/DOV6ika5C9ECfolu/Pyo8FXt73hffPB/v23jqQWqnOL21nc6E9XZ3HU7EsSHjVxGA9tabsU753n7c/Sm6O7vxqnffUiqFOQUIAKcFphDoafcRnQKY4zSiiUImqsHifcOF/62pfi5IXv1Mb++Jd//vADmmFyrglrARBKUKGzQueYs7H55PRwzKvOP1OPGCcsN8OXn6++9Jy/20jbG4+7sVs/uP5hJ3jtt5O3ro6bgQEJzXptijCz+gRQL6q2AC5kJQCIcJJg65HylZ/WfnAZTd/T1JkEoY6rMtnd0BcuR1E5uPJXE4kFuYQcRJbgQuFimbORcOpYjf7wavXJxyv/jDdW054AJ+EKwJId3wz3msPe5afD/sR7/29xNdD8xua8l5wcBWoS0KylPGo/lh99u/LUJen3WAk8UQdS4AgV1TAIPFh0Bz9/npcuBqNYp5er4PSf58lWVNBNF7AO5Zr/0jPEyNTMILA28cpIY6f0TdoPz22MDgal+u8e+d5os/X9b7UmlkIs9lOeQ3LyFDqMRJKitRXWd1qHwYVOpZXCu9W4lEqpFA+HQS1mFE2OO6XN9clRMOx/8ytpueZbt9iqSqhkNOU027SnoJaoe2Z7fFcmdIDv0lj22/XdzcG/Ig4OV/aq46PaZPBs+yOElSeq3Gx6nXYaBBnEM9Zmakp3ShEUEpr4buviezvPHQerB+ULf9r5Bp05//lnB7Xdykl3rX/7uLQmJrYIEw2CctioiVEUrsHNgPLn/Jl2oKrzQ793o82PTxqrnWDo7zlzUN1udW9udW4cNL7YHB8OK41SasZS6Udbvkvpx9BTWpDTSqCyoIMqUDLwzL3OO+8d9te2RxJttz+t99v36o966WS1t/95tOGn40TCXri22btd6dw5GaUiUmCjEJKRXgpCrzOYnEOtLG+8b2598u9Vjgbh6sqg3Tzeb9cvwlpJE+dUrO2W1q+3njnqJod9BALVOYtysFUK80BlpkUKhB77ncnP3nZJWBv49RtbTzOdVPvtbnmLJlFrjNOV4f3Hun+/ds87HlhfMlAKTFVO5ZpaQCnjgDMO9QhXr43u3Bg8sRYbiIEfJGOUHawFReFoUx/JlU+hqWM0nXu5muWdKzPcF5lEAL6gN9RrdwSBv9a5FY2PjRJpAmthjSamTHO9jbc/Ri2wdt7L2YIzxeCZcZlxWQCBw+DEwdgEvrMKC1hLk8KkNkkbEr/2rraPXMmfqenpSSwL6pcNjVxJVAHxcL5iYZxnUktvFK5UB4ewJp2kW+X4N38xb747Wo3UOE5lRgsOQzMWLc76DC4FCWO1WcZj6yZJHMhhtFodHGiaGCfb5ck7/3A/fjMOnS0MEi2Ak0MtC5YEnHNZSdJa9cgwUCNBaCc1xPWVICgHr191L/4iSQZJ4NFpEXcW8hHAdOCcsXyAimCUYH/gfX0HlUgc/YOe/v4T/uTXozf+iMimgS9zT8SzNkcBcupNddFV5AsSoxSNGrfXaCHtrrvfhw9tlJxTcQpCVUlmALk51wGSqvqQBPlpPIFxGqcgEXgIPTilA7NuJQFIbk9n16uzIQ9/Ef0lpsg6ClkJ80fGTYvMqlbMG0yLlnip8WJeV6Ej8yhasL1ZLF1iBpfYzv8AJff/40L+G+QAAAAASUVORK5CYII=">
<style>
:root{--bg:#0b1220;--panel:#111c2e;--panel2:#16233a;--line:#243449;--text:#e2e8f0;--muted:#94a3b8;--green:#22c55e;--red:#ef4444;--amber:#f59e0b;--blue:#3b82f6}
*{box-sizing:border-box}
body{font-family:system-ui,Arial,sans-serif;margin:0;background:var(--bg);color:var(--text)}
header{background:#0f172a;border-bottom:1px solid var(--line);padding:10px 18px;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
header h1{font-size:20px;margin:0}
header h1 img{width:32px;height:32px;border-radius:7px;vertical-align:-9px;margin-right:2px}
header .sub{color:var(--muted);font-size:13px;margin-top:2px}
header .right{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
header .clock{color:var(--muted);font-size:13px;margin-right:6px}
main{max-width:1560px;margin:0 auto;padding:14px 16px 30px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px;margin-bottom:14px}
button{padding:7px 13px;border-radius:7px;border:1px solid #475569;background:#1e293b;color:var(--text);cursor:pointer}
button:hover{border-color:#64748b}
button.primary{background:#14532d;border-color:#14532d;color:#fff}
button.danger{border-color:#b91c1c;color:#fca5a5}
button.active{background:#1d4ed8;border-color:#1d4ed8;color:#fff}
input,select,textarea{padding:7px 9px;border:1px solid #475569;border-radius:7px;background:#0f172a;color:var(--text);width:100%;margin:4px 0}
input[type=checkbox]{width:auto}
table{width:100%;border-collapse:collapse;min-width:1180px}
th,td{border-bottom:1px solid var(--line);padding:8px 9px;text-align:left;font-size:13px;vertical-align:top}
th{color:var(--muted);font-weight:600;white-space:nowrap;position:sticky;top:0;background:var(--panel)}
tbody tr:hover{background:#1a2942}
tbody tr{cursor:pointer}
.badge{display:inline-block;padding:2px 8px;border-radius:10px;font-size:12px;background:#334155;color:#e2e8f0}
.badge.online,.badge.approved{background:#14532d;color:#bbf7d0}
.badge.offline,.badge.rejected,.badge.revoked{background:#7f1d1d;color:#fecaca}
.badge.pending{background:#713f12;color:#fde68a}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px;vertical-align:middle}
.dot.on{background:var(--green)}.dot.off{background:var(--red)}
.muted{color:var(--muted);font-size:12px}
.small{font-size:12px;color:var(--muted);line-height:1.45}
.big{font-size:24px;font-weight:700;line-height:1.1}
.bar{height:7px;border-radius:4px;background:#334155;overflow:hidden;margin:4px 0}
.bar>i{display:block;height:100%;background:var(--green)}
.bar>i.warn{background:var(--amber)}.bar>i.bad{background:var(--red)}
.cards{display:grid;grid-template-columns:repeat(7,1fr);gap:10px;margin-bottom:14px}
.cards .card{margin:0;padding:12px 14px}
.cards .lbl{color:var(--muted);font-size:12px;margin-top:3px}
.tabs{display:flex;gap:4px;flex-wrap:wrap;margin-bottom:14px}
.tabs button{border:none;background:none;font-weight:600;padding:9px 13px;color:var(--muted)}
.tabs button.active{color:#fff;border-bottom:2px solid #3b82f6;border-radius:0}
.tabs button:hover{color:#fff}
.toolbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:12px}
.toolbar input,.toolbar select{width:auto;margin:0}
.toolbar .grow{flex:1;min-width:180px}
pre{background:#020617;color:#e5e7eb;padding:10px;border-radius:8px;overflow:auto;font-size:12px}
.hidden{display:none}
code{background:#1e293b;padding:1px 5px;border-radius:4px;font-size:12px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.machine-cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:12px}
.machine-cards .card{margin:0}
.ok{color:var(--green)}.bad{color:var(--red)}.warn{color:var(--amber)}
.scrollx{overflow-x:auto}
@media (max-width:1200px){.cards{grid-template-columns:repeat(4,1fr)}}
@media (max-width:760px){.cards{grid-template-columns:repeat(2,1fr)}.grid2{grid-template-columns:1fr}}
</style>
</head>
<body>
<header>
  <div>
    <h1><img src="data:image/png;base64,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" alt="Mango" width="32" height="32"> Mango Server — Quản lý máy</h1>
    <div class="sub">Theo dõi realtime PC client · Ping / SSH / RDP · <span id="subStats">—</span></div>
  </div>
  <div class="right">
    <span class="clock" id="clock">—</span>
    <button class="primary" onclick="doScanNow()">Quét ngay</button>
    <button onclick="showPending()">Máy chờ duyệt (<span id="pendingCount">0</span>)</button>
    <button onclick="showTab('config')">Cài đặt</button>
    <button onclick="doLogout()">Đăng xuất</button>
  </div>
</header>
<main>
<div id="loginBox" class="card hidden">
  <h2>Đăng nhập quản trị</h2>
  <p class="muted">Nhập mật khẩu quản trị Server (Quản trị viên đặt lúc cài Server).</p>
  <input id="pw" type="password" placeholder="Mật khẩu quản trị" onkeydown="if(event.key==='Enter')doLogin()">
  <button class="primary" onclick="doLogin()">Đăng nhập</button>
  <p id="loginErr" style="color:#fca5a5"></p>
</div>
<div id="app" class="hidden">
  <div class="cards" id="overviewCards">
    <div class="card"><div class="big" id="vTotal">—</div><div class="lbl">Tổng máy</div></div>
    <div class="card"><div class="big ok" id="vOnline">—</div><div class="lbl">Đang bật</div></div>
    <div class="card"><div class="big bad" id="vOffline">—</div><div class="lbl">Offline</div></div>
    <div class="card"><div class="big" id="vSsh">—</div><div class="lbl">SSH 22 mở</div></div>
    <div class="card"><div class="big" id="vRdp">—</div><div class="lbl">RDP 3389 mở</div></div>
    <div class="card"><div class="big" style="font-size:17px" id="vLastScan">—</div><div class="lbl">Lần quét cuối</div></div>
    <div class="card"><div class="big" style="font-size:17px" id="vHistory">—</div><div class="lbl">Lịch sử quét</div></div>
  </div>

  <div class="toolbar card">
    <input id="q" class="grow" placeholder="Tìm tên / IP..." oninput="renderTable()">
    <select id="fStatus" onchange="renderTable()">
      <option value="all">Tất cả</option>
      <option value="online">Đang bật</option>
      <option value="offline">Offline</option>
      <option value="pending">Chờ duyệt</option>
    </select>
    <span class="muted" id="refreshNote">Tự làm mới mỗi 10 giây</span>
    <button id="viewTableBtn" class="active" onclick="setView('table')">Bảng</button>
    <button id="viewCardsBtn" onclick="setView('cards')">Thẻ</button>
    <span class="muted" id="updatedAt"></span>
  </div>

  <div class="tabs card" style="padding:4px 10px">
    <button data-tab="dashboard" class="active" onclick="showTab('dashboard')">Dashboard</button>
    <button data-tab="report" onclick="showTab('report')">Báo cáo</button>
    <button data-tab="logs" onclick="showTab('logs')">Logs máy</button>
    <button data-tab="audit" onclick="showTab('audit')">Nhật ký thao tác</button>
    <button data-tab="tokens" onclick="showTab('tokens')">Token Agent</button>
    <button data-tab="oauth" onclick="showTab('oauth')">OAuth (Gemini/Claude)</button>
    <button data-tab="config" onclick="showTab('config')">Cấu hình</button>
    <button data-tab="server" onclick="showTab('server')">Quản lý Server</button>
    <button data-tab="downloads" onclick="showTab('downloads')">Tải về</button>
  </div>

  <div id="tab-dashboard">
    <div id="tableWrap" class="card scrollx" style="padding:6px 10px">
      <table>
        <thead><tr>
          <th>#</th><th>Máy</th><th>IP</th><th>Trạng thái</th><th>Ping</th><th>SSH</th><th>RDP</th>
          <th>CPU</th><th>RAM</th><th>GPU</th><th>Ổ đĩa</th>
        </tr></thead>
        <tbody id="machineRows"><tr><td colspan="11" class="muted">Đang tải...</td></tr></tbody>
      </table>
    </div>
    <div id="cardsWrap" class="machine-cards hidden"></div>
    <div id="machineDetail" class="card hidden"></div>
  </div>

  <div id="tab-report" class="card hidden"><h2>Báo cáo</h2><div id="reportBody" class="muted">Chưa có dữ liệu.</div></div>

  <div id="tab-logs" class="card hidden">
    <h2>Logs máy</h2>
    <select id="logMachine" onchange="loadMachineLogs()"></select>
    <button onclick="loadMachineLogs()">Tải lại</button>
    <pre id="logList">Chọn máy để xem log.</pre>
  </div>

  <div id="tab-audit" class="card hidden">
    <h2>Nhật ký thao tác (chỉ metadata, không ghi tham số đầy đủ)</h2>
    <button onclick="loadAudit()">Tải lại</button>
    <pre id="auditOut"></pre>
  </div>

  <div id="tab-tokens" class="card hidden">
    <h2>Token Agent</h2>
    <input id="tokName" placeholder="Tên Agent (vd: Muse)">
    <input id="tokMachines" placeholder="Máy được chạm: * hoặc machine_id, cách nhau bằng dấu phẩy">
    <input id="tokGroups" placeholder="Nhóm tool: read,control,files,admin (cách nhau bằng dấu phẩy)">
    <button class="primary" onclick="createToken()">Tạo token mới</button>
    <pre id="tokOut" class="hidden"></pre>
    <div id="tokEdit"></div>
    <div id="tokList"></div>
  </div>

  <div id="tab-oauth" class="card hidden">
    <h2>OAuth client — cho Gemini / Claude / MCP client chuẩn</h2>
    <p class="muted">Gemini từ chối bearer token tĩnh và bắt buộc OAuth. Cách dùng: tạo OAuth client ở đây, lấy <b>client ID + client secret</b> (secret chỉ hiện 1 lần) dán vào form add MCP của Gemini, cùng các URL bên dưới. Gemini cũng có thể tự đăng ký client động (không cần tạo tay) — lúc đó admin chọn máy + nhóm tool trên trang xác nhận.</p>
    <h3>Endpoint dùng cho Gemini</h3>
    <pre id="oauthEndpoints">Đang tải...</pre>
    <h3>URL công khai của server</h3>
    <p class="muted">Dùng cho metadata OAuth và kiểm tra audience của token. Mặc định là URL Cloudflare Tunnel của server này.</p>
    <input id="oauthBaseUrl" placeholder="https://your-server.example.com">
    <button class="primary" onclick="saveOAuthBaseUrl()">Lưu URL công khai</button>
    <h3>Tạo OAuth client mới</h3>
    <input id="oauthName" placeholder="Tên client (vd: Gemini, Claude)">
    <input id="oauthMachines" placeholder="Máy được chạm: * hoặc machine_id, cách nhau bằng dấu phẩy (để trống = chọn lúc xác nhận)">
    <input id="oauthGroups" placeholder="Nhóm tool: read,control,files,admin (cách nhau bằng dấu phẩy)">
    <input id="oauthRedirects" placeholder="Redirect URI, cách nhau bằng dấu phẩy — callback Gemini/Claude được chấp nhận sẵn, có thể để trống">
    <button class="primary" onclick="createOAuthClient()">Tạo OAuth client</button>
    <pre id="oauthOut" class="hidden"></pre>
    <div id="oauthEdit"></div>
    <div id="oauthList"></div>
  </div>

  <div id="tab-config" class="card hidden">
    <h2>Cấu hình Server</h2>
    <h3>Thông tin Server (chỉ xem)</h3>
    <pre id="configOut"></pre>
    <h3>Thêm máy mới</h3>
    <p class="muted">Không cần mã đăng ký: cài MangoClient lên máy mới, máy sẽ tự xuất hiện trong danh sách ở trạng thái <b>Chờ duyệt</b> (kèm tên máy, IP và thời gian đăng ký). Kiểm tra đúng máy của mình rồi bấm vào máy và chọn <b>Duyệt</b> — chưa duyệt thì không điều khiển được.</p>
    <button class="primary" onclick="showPending()">Xem máy chờ duyệt</button>
    <h3>Đổi mật khẩu quản trị</h3>
    <input id="pwCurrent" type="password" placeholder="Mật khẩu hiện tại">
    <input id="pwNew1" type="password" placeholder="Mật khẩu mới (tối thiểu 4 ký tự)">
    <input id="pwNew2" type="password" placeholder="Nhập lại mật khẩu mới">
    <button class="primary" onclick="changePassword()">Đổi mật khẩu</button>
    <p id="configMsg" style="color:#fca5a5"></p>
    <h3>Gói Client (nâng cấp từ xa)</h3>
    <p class="muted">Upload file zip gói client rồi bấm "Nâng cấp" trong chi tiết máy.</p>
    <input id="pkgVersion" placeholder="Phiên bản (vd: 2.1.4)">
    <input id="pkgNote" placeholder="Ghi chú (không bắt buộc)">
    <label><input id="pkgRestart" type="checkbox" style="width:auto"> Cần khởi động lại máy sau khi nâng cấp</label>
    <input id="pkgFile" type="file" accept=".zip">
    <button class="primary" onclick="uploadPackage()">Upload gói</button>
    <div id="pkgList"></div>
  </div>

  <div id="tab-server" class="card hidden">
    <h2>Quản lý Server</h2>
    <p id="serverInfo" class="muted">Đang tải thông tin Server…</p>
    <h3>Sao lưu registry</h3>
    <p class="muted">Tải file registry.json hiện tại (danh sách máy) về máy.</p>
    <button onclick="downloadRegistryBackup()">Tải sao lưu registry</button>
    <h3>Khôi phục registry</h3>
    <p class="muted">Thay toàn bộ danh sách máy bằng file sao lưu đã tải. Registry hiện tại sẽ được sao lưu trước.</p>
    <input id="restoreFile" type="file" accept=".json">
    <button class="primary" onclick="restoreRegistry()">Khôi phục registry</button>
    <p id="restoreMsg" class="muted"></p>
    <h3>Snapshot + rollback toàn bộ Server</h3>
    <p class="muted">Snapshot gồm code Server + toàn bộ dữ liệu (máy/scope, mật khẩu quản trị, token Agent, OAuth, gói nâng cấp, file cài đặt, khóa ký). Restore sẽ tự tạo snapshot dự phòng trước, dừng Server, thay code+dữ liệu, chạy lại và kiểm tra sức khỏe; nếu lỗi sẽ tự quay về bản trước restore. File export chứa dữ liệu nhạy cảm (hash token/mật khẩu) — giữ như file mật khẩu.</p>
    <input id="snapName" placeholder="Tên snapshot (vd: truoc-nang-cap-1.4.0)">
    <button class="primary" onclick="createSnapshot()">Tạo snapshot</button>
    <button onclick="loadSnapshots()">Tải danh sách</button>
    <p id="snapMsg" class="muted"></p>
    <div id="snapList"><p class="muted">Chưa tải danh sách snapshot.</p></div>
    <h3>Khởi động lại Server</h3>
    <p class="muted">Server sẽ dừng rồi tự chạy lại trong ~15 giây. Trang sẽ tự tải lại.</p>
    <button class="danger" onclick="restartServer()">Khởi động lại Server</button>
    <p id="restartMsg" class="muted"></p>
    <h3>Log Server</h3>
    <select id="logLines" style="width:auto;display:inline-block">
      <option value="100">100 dòng</option>
      <option value="200" selected>200 dòng</option>
      <option value="500">500 dòng</option>
    </select>
    <button onclick="loadServerLogs()">Tải log Server</button>
    <pre id="serverLogOut" style="max-height:400px;overflow:auto">Chưa tải log.</pre>
  </div>

  <div id="tab-downloads" class="card hidden">
    <h2>Tải về — File cài đặt</h2>
    <p class="muted">Tải file cài đặt về máy để cài mới, không cần tìm file nữa. Chỉ Quản trị viên đã đăng nhập mới thấy trang này; file không công khai.</p>
    <div id="dlBody"><p class="muted">Đang tải…</p></div>
    <h3>Upload file cài đặt</h3>
    <p class="muted">Upload file .exe / .zip / .apk / .tar.gz / .tgz / .sh / .deb (tối đa 200MB). File cài đặt Windows (Setup .exe), Linux (.tar.gz / install_server.sh), macOS và file Server upload ở đây sau khi build xong.</p>
    <select id="instKind" style="width:auto;display:inline-block">
      <option value="client">Client Windows</option>
      <option value="client-linux">Client Linux</option>
      <option value="client-macos">Client macOS</option>
      <option value="server">Server</option>
      <option value="other">Khác</option>
    </select>
    <input id="instNote" placeholder="Ghi chú (vd: bản chuẩn / CustomHost)">
    <input id="instFile" type="file" accept=".exe,.zip,.apk,.tar.gz,.tgz,.sh,.deb">
    <button class="primary" onclick="uploadInstaller()">Upload file cài đặt</button>
    <p id="instMsg" class="muted"></p>
  </div>
</div>
</main>
<script>
let OV=null, VIEW='table', REFRESH_TIMER=null, CSRF='';
// 1.2.2: mọi API POST của dashboard cần CSRF token (header X-CSRF-Token).
// Token lấy từ response /api/login hoặc cookie ms_csrf (không httponly).
function readCsrfCookie(){ const m=document.cookie.match(/(?:^|; )ms_csrf=([^;]*)/); return m?decodeURIComponent(m[1]):''; }
async function api(path, opts={}){
  const method=(opts.method||'GET').toUpperCase();
  const headers={'Content-Type':'application/json', ...opts.headers};
  if(method!=='GET'){ headers['X-CSRF-Token']=CSRF||readCsrfCookie(); }
  const r = await fetch(path, {headers, ...opts});
  const t = await r.json().catch(()=>({}));
  if(r.status===401){ showLogin(); throw new Error('Chưa đăng nhập'); }
  if(r.status===403 && t.error==='csrf'){ alert('Phiên đã hết hạn hoặc CSRF không hợp lệ, hãy đăng nhập lại.'); showLogin(); throw new Error('CSRF'); }
  if(!r.ok) throw new Error(t.error||('HTTP '+r.status));
  return t;
}
function showLogin(){ document.getElementById('loginBox').classList.remove('hidden'); document.getElementById('app').classList.add('hidden'); if(REFRESH_TIMER){clearInterval(REFRESH_TIMER);REFRESH_TIMER=null;} }
function showApp(){ document.getElementById('loginBox').classList.add('hidden'); document.getElementById('app').classList.remove('hidden'); }
async function doLogin(){
  const pw=document.getElementById('pw').value;
  try{ const r=await api('/api/login',{method:'POST',body:JSON.stringify({password:pw})}); if(r.csrf_token) CSRF=r.csrf_token; document.getElementById('loginErr').textContent=''; showApp(); startAutoRefresh(); loadAll(); }
  catch(e){ document.getElementById('loginErr').textContent='Mật khẩu không đúng.'; }
}
async function doLogout(){ try{await api('/api/logout',{method:'POST',body:'{}'});}catch(e){} showLogin(); }
function startAutoRefresh(){ if(REFRESH_TIMER) clearInterval(REFRESH_TIMER); REFRESH_TIMER=setInterval(()=>{ loadOverview(); }, 10000); }
function tickClock(){ const d=new Date(); const p=n=>String(n).padStart(2,'0'); document.getElementById('clock').textContent=p(d.getHours())+':'+p(d.getMinutes())+':'+p(d.getSeconds())+' '+p(d.getDate())+'/'+p(d.getMonth()+1)+'/'+d.getFullYear(); }
setInterval(tickClock,1000); tickClock();
function fmtTime(ts){ if(!ts) return '—'; const d=new Date(ts*1000); const p=n=>String(n).padStart(2,'0'); return p(d.getHours())+':'+p(d.getMinutes())+':'+p(d.getSeconds())+' '+p(d.getDate())+'/'+p(d.getMonth()+1)+'/'+d.getFullYear(); }
function fmtClock(ts){ if(!ts) return '—'; const d=new Date(ts*1000); const p=n=>String(n).padStart(2,'0'); return p(d.getHours())+':'+p(d.getMinutes())+':'+p(d.getSeconds()); }
function esc(s){ return String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }
function barCls(p){ return p>=90?'bad':(p>=70?'warn':''); }
function bar(p){ p=Math.max(0,Math.min(100,p||0)); return `<div class="bar"><i class="${barCls(p)}" style="width:${p}%"></i></div>`; }
function showTab(name){
  document.querySelectorAll('.tabs button[data-tab]').forEach(b=>b.classList.toggle('active', b.dataset.tab===name));
  ['dashboard','report','logs','audit','tokens','oauth','config','server','downloads'].forEach(t=>document.getElementById('tab-'+t).classList.toggle('hidden', t!==name));
  if(name==='dashboard') loadOverview();
  if(name==='report') renderReport();
  if(name==='logs') loadMachineLogs();
  if(name==='audit') loadAudit();
  if(name==='tokens') loadTokens();
  if(name==='oauth') loadOAuth();
  if(name==='config') loadConfig();
  if(name==='server'){ loadServerInfo(); loadServerLogs(); loadSnapshots(); }
  if(name==='downloads') loadDownloads();
}
function loadAll(){ loadOverview(); loadTokens(); loadOAuth(); loadAudit(); loadConfig(); loadDownloads(); }
function showPending(){ showTab('dashboard'); document.getElementById('fStatus').value='pending'; renderTable(); }
async function loadOverview(){
  try{
    const d=await api('/api/machines/overview');
    OV=d;
    const c=d.counts||{};
    document.getElementById('vTotal').textContent=c.total??'—';
    document.getElementById('vOnline').textContent=c.online??'—';
    document.getElementById('vOffline').textContent=c.offline??'—';
    document.getElementById('vSsh').textContent=c.ssh_open??'—';
    document.getElementById('vRdp').textContent=c.rdp_open??'—';
    document.getElementById('vLastScan').textContent=fmtClock(d.last_scan_at);
    document.getElementById('vHistory').textContent=(d.scan_count||0)+' lần quét';
    document.getElementById('subStats').textContent='Tổng '+(c.total||0)+' máy · '+(c.online||0)+' đang bật · '+(c.offline||0)+' offline · '+(c.pending||0)+' chờ duyệt';
    const pc=document.getElementById('pendingCount'); if(pc) pc.textContent=c.pending||0;
    document.getElementById('updatedAt').textContent='Cập nhật: '+fmtClock(d.last_scan_at)+' · Stats: '+fmtClock(d.last_stats_at);
    renderTable();
    const sel=document.getElementById('logMachine');
    if(sel && sel.options.length===0) fillLogMachines();
  }catch(e){ /* giữ dữ liệu cũ khi lỗi mạng thoáng qua */ }
}
function filteredMachines(){
  if(!OV) return [];
  const q=(document.getElementById('q').value||'').toLowerCase();
  const f=document.getElementById('fStatus').value;
  return (OV.machines||[]).filter(m=>{
    if(f==='online' && !m.online) return false;
    if(f==='offline' && m.online) return false;
    if(f==='pending' && m.status!=='pending') return false;
    if(q){
      const s=((m.name||'')+' '+(m.machine_id||'')+' '+(m.last_ip||'')+' '+((m.stats&&m.stats.hostname)||'')).toLowerCase();
      if(!s.includes(q)) return false;
    }
    return true;
  });
}
function cpuCell(m){
  const s=m.stats;
  if(!s) return '<span class="muted">—</span>';
  const pct=(s.cpu_percent??null);
  const model=s.cpu_model||s.cpu||'';
  const cores=s.cpu_cores||s.cpu_logical||'';
  const ghz=s.cpu_ghz? (Number(s.cpu_ghz).toFixed(1)+' GHz') : '';
  const sub=[model, cores? (cores+' nhân'):'', ghz].filter(Boolean).join(' · ');
  return `<b>${pct===null||pct===undefined?'—':Number(pct).toFixed(0)+'%'}</b>${pct!==null&&pct!==undefined?bar(pct):''}<div class="small">${esc(sub)||'—'}</div>`;
}
function ramCell(m){
  const s=m.stats;
  if(!s || s.memory_total_gb===undefined) return '<span class="muted">—</span>';
  const total=Number(s.memory_total_gb||0);
  const pct=s.memory_used_percent!==undefined? Number(s.memory_used_percent) : 0;
  const used=(s.memory_used_gb!==undefined)? Number(s.memory_used_gb||0) : (total*pct/100);
  let detail='';
  if(Array.isArray(s.memory_detail) && s.memory_detail.length){
    const kinds={};
    s.memory_detail.forEach(d=>{ const k=(d.type||'RAM')+'-'+(d.speed_mhz||'?'); kinds[k]=(kinds[k]||0)+1; });
    detail=Object.entries(kinds).map(([k,n])=>k+' · '+n+' thanh').join('; ');
  }
  return `<b>${used.toFixed(1)} / ${total.toFixed(1)} GB</b>${bar(pct)}<div class="small">${esc(detail)||'—'}</div>`;
}
function gpuCell(m){
  const s=m.stats;
  if(!s || !Array.isArray(s.gpu) || !s.gpu.length) return '<span class="muted">—</span>';
  return s.gpu.map(g=>{
    const pct=g.usage_percent;
    const vram=g.vram_gb? ('VRAM '+Number(g.vram_gb).toFixed(1)+' GB') : '';
    const temp=g.temperature_c!==null&&g.temperature_c!==undefined? (Number(g.temperature_c).toFixed(0)+'°C') : '';
    const pw=g.power_w!==null&&g.power_w!==undefined? (Number(g.power_w).toFixed(1)+' W') : '';
    const sub=[g.driver_version?('drv '+g.driver_version):'', vram, temp, pw].filter(Boolean).join(' · ');
    return `<b>${pct===null||pct===undefined?'—':Number(pct).toFixed(0)+'%'}</b>${pct!==null&&pct!==undefined?bar(pct):''}<div class="small">${esc(g.name||'')}${sub?' · '+esc(sub):''}</div>`;
  }).join('');
}
function diskCell(m){
  const s=m.stats;
  if(!s || !Array.isArray(s.disks) || !s.disks.length) return '<span class="muted">—</span>';
  return s.disks.map(d=>{
    const label=(d.mountpoint||d.device||'').replace('\\','');
    return `<div><b>${esc(label)}: ${Number(d.used_gb||0).toFixed(0)}/${Number(d.total_gb||0).toFixed(0)} GB (${Number(d.used_percent||0).toFixed(0)}%)</b>${bar(d.used_percent||0)}</div>`;
  }).join('');
}
function machineNameCell(m){
  const s=m.stats||{};
  const sub=[s.hostname||'', s.user||'', m.status==='pending'?('Đăng ký: '+fmtTime(m.created_at)):''].filter(Boolean).join(' · ');
  // 1.2.2: cảnh báo tên trùng — có thể là máy giả mạo tên máy thật.
  const dup=(OV&&OV.duplicate_names||[]).some(n=>n.toLowerCase()===(m.name||'').toLowerCase());
  const warn=dup?' <span class="badge bad" title="Đã có máy khác cùng tên này — kiểm tra kỹ trước khi duyệt">⚠ TRÙNG TÊN</span>':'';
  return `<b>${esc(m.name||m.machine_id)}</b>${warn}<div class="small">${esc(sub)}${m.client_version?' · v'+esc(m.client_version):''}</div>`;
}
function renderTable(){
  const rows=filteredMachines();
  const tb=document.getElementById('machineRows');
  if(!rows.length){ tb.innerHTML='<tr><td colspan="11" class="muted">Không có máy nào khớp bộ lọc.</td></tr>'; }
  else{
    tb.innerHTML=rows.map((m,i)=>{
      const st=m.online?'<span class="dot on"></span>Đang bật':'<span class="dot off"></span>Offline';
      const ping=m.ping_ms===null||m.ping_ms===undefined?'<span class="muted">—</span>':('<b class="'+(m.ping_ms<50?'ok':(m.ping_ms<200?'warn':'bad'))+'">'+m.ping_ms+' ms</b>');
      return `<tr onclick="showMachine('${esc(m.machine_id)}')">
        <td>${i+1}</td><td>${machineNameCell(m)}</td><td>${esc(m.last_ip||'—')}</td>
        <td>${st}<br><span class="badge ${esc(m.status)}">${m.status==='pending'?'Chờ duyệt':esc(m.status)}</span>${m.status==='pending'?'<div class="small">Đăng ký: '+fmtTime(m.created_at)+'</div>':''}<div class="small">Scope: ${esc(scopeLabel(m))}</div></td>
        <td>${ping}</td>
        <td>${m.ssh_open?'<span class="ok">Mở</span>':'<span class="muted">Đóng</span>'}</td>
        <td>${m.rdp_open?'<span class="ok">Mở</span>':'<span class="muted">Đóng</span>'}</td>
        <td>${cpuCell(m)}</td><td>${ramCell(m)}</td><td>${gpuCell(m)}</td><td>${diskCell(m)}</td>
      </tr>`;
    }).join('');
  }
  renderCardsView(rows);
}
function renderCardsView(rows){
  const w=document.getElementById('cardsWrap');
  if(VIEW!=='cards'){ return; }
  if(!rows.length){ w.innerHTML='<div class="card muted">Không có máy nào khớp bộ lọc.</div>'; return; }
  w.innerHTML=rows.map(m=>{
    const st=m.online?'<span class="dot on"></span>Đang bật':'<span class="dot off"></span>Offline';
    return `<div class="card" onclick="showMachine('${esc(m.machine_id)}')" style="cursor:pointer">
      ${machineNameCell(m)} <span class="badge ${esc(m.status)}">${m.status==='pending'?'Chờ duyệt':esc(m.status)}</span>
      <div class="small">IP ${esc(m.last_ip||'—')} · ${st} · Ping ${m.ping_ms??'—'} ms · SSH ${m.ssh_open?'Mở':'Đóng'} · RDP ${m.rdp_open?'Mở':'Đóng'} · Scope: ${esc(scopeLabel(m))}</div>
      <div style="margin-top:8px"><div class="small">CPU</div>${cpuCell(m)}</div>
      <div style="margin-top:6px"><div class="small">RAM</div>${ramCell(m)}</div>
      <div style="margin-top:6px"><div class="small">GPU</div>${gpuCell(m)}</div>
      <div style="margin-top:6px"><div class="small">Ổ đĩa</div>${diskCell(m)}</div>
    </div>`;
  }).join('');
}
function setView(v){
  VIEW=v;
  document.getElementById('viewTableBtn').classList.toggle('active', v==='table');
  document.getElementById('viewCardsBtn').classList.toggle('active', v==='cards');
  document.getElementById('tableWrap').classList.toggle('hidden', v!=='table');
  document.getElementById('cardsWrap').classList.toggle('hidden', v!=='cards');
  renderTable();
}
async function doScanNow(){
  try{ await api('/api/machines/scan-now',{method:'POST',body:'{}'}); document.getElementById('updatedAt').textContent='Đang quét...'; setTimeout(loadOverview, 4000); }
  catch(e){ alert('Lỗi: '+e.message); }
}
function renderReport(){
  const el=document.getElementById('reportBody');
  if(!OV){ el.textContent='Chưa có dữ liệu.'; return; }
  const rows=OV.machines||[];
  const totRam=rows.reduce((a,m)=>a+Number((m.stats&&m.stats.memory_total_gb)||0),0);
  const totDisk=rows.reduce((a,m)=>a+((m.stats&&m.stats.disks||[]).reduce((x,d)=>x+Number(d.total_gb||0),0)),0);
  const usedDisk=rows.reduce((a,m)=>a+((m.stats&&m.stats.disks||[]).reduce((x,d)=>x+Number(d.used_gb||0),0)),0);
  const avgCpu=rows.length? (rows.reduce((a,m)=>a+Number((m.stats&&m.stats.cpu_percent)||0),0)/rows.length):0;
  const byCpu=[...rows].sort((a,b)=>Number((b.stats&&b.stats.cpu_percent)||0)-Number((a.stats&&a.stats.cpu_percent)||0)).slice(0,5);
  const byDisk=[...rows].sort((a,b)=>{ const pa=Math.max(0,...((a.stats&&a.stats.disks||[]).map(d=>Number(d.used_percent||0)))); const pb=Math.max(0,...((b.stats&&b.stats.disks||[]).map(d=>Number(d.used_percent||0)))); return pb-pa; }).slice(0,5);
  const issues=rows.filter(m=>!m.online || ((m.stats&&m.stats.disks||[]).some(d=>Number(d.used_percent||0)>=90)) || Number((m.stats&&m.stats.cpu_percent)||0)>=90);
  el.innerHTML=`<div class="grid2">
    <div class="card"><div class="big">${rows.length}</div><div class="lbl">Tổng máy · ${(OV.counts&&OV.counts.online)||0} đang bật · ${(OV.counts&&OV.counts.offline)||0} offline</div>
    <div class="small" style="margin-top:8px">Tổng RAM: ${totRam.toFixed(1)} GB · Tổng ổ đĩa: ${totDisk.toFixed(0)} GB (đã dùng ${usedDisk.toFixed(0)} GB) · CPU trung bình: ${avgCpu.toFixed(1)}%</div></div>
    <div class="card"><div class="big" style="color:${issues.length?'#f59e0b':'#22c55e'}">${issues.length}</div><div class="lbl">Máy cần chú ý (offline / ổ đĩa ≥90% / CPU ≥90%)</div>
    <div class="small" style="margin-top:8px">${issues.length? issues.map(m=>esc(m.name||m.machine_id)).join(', ') : 'Không có.'}</div></div>
  </div>
  <div class="grid2" style="margin-top:12px">
    <div class="card"><h3>Top CPU</h3>${byCpu.map(m=>`<div>${esc(m.name||m.machine_id)} — <b>${Number((m.stats&&m.stats.cpu_percent)||0).toFixed(0)}%</b></div>`).join('')||'<div class="muted">—</div>'}</div>
    <div class="card"><h3>Top ổ đĩa đầy</h3>${byDisk.map(m=>{ const p=Math.max(0,...((m.stats&&m.stats.disks||[]).map(d=>Number(d.used_percent||0)))); return `<div>${esc(m.name||m.machine_id)} — <b>${p.toFixed(0)}%</b></div>`; }).join('')||'<div class="muted">—</div>'}</div>
  </div>
  <p class="muted">Số liệu stats cập nhật mỗi 5 phút (lần cuối: ${fmtTime(OV.last_stats_at)}); ping cập nhật mỗi 10 giây (lần cuối: ${fmtTime(OV.last_scan_at)}).</p>`;
}
function fillLogMachines(){
  const sel=document.getElementById('logMachine');
  sel.innerHTML=(OV.machines||[]).map(m=>`<option value="${esc(m.machine_id)}">${esc(m.name||m.machine_id)}</option>`).join('');
  if(sel.options.length) loadMachineLogs();
}
async function loadMachineLogs(){
  const sel=document.getElementById('logMachine');
  const id=sel.value; if(!id) return;
  try{
    const d=await api('/api/audit?limit=500');
    const rows=(d.entries||[]).filter(e=>e.machine_id===id);
    document.getElementById('logList').textContent=rows.length? rows.map(e=>JSON.stringify(e)).join('\n') : 'Chưa có log cho máy này.';
  }catch(e){ document.getElementById('logList').textContent='Lỗi: '+e.message; }
}
async function showMachine(id){
  if(!OV) return;
  const m=(OV.machines||[]).find(x=>x.machine_id===id); if(!m) return;
  const el=document.getElementById('machineDetail');
  el.classList.remove('hidden');
  const dup=(OV.duplicate_names||[]).some(n=>n.toLowerCase()===(m.name||'').toLowerCase());
  el.innerHTML=`<h3>${esc(m.name)} <code>${esc(m.machine_id)}</code></h3>
  <p class="muted">Trạng thái: <b>${m.status==='pending'?'Chờ duyệt':esc(m.status)}</b> • Đăng ký lúc: <b>${fmtTime(m.created_at)}</b> • IP: <b>${esc(m.last_ip||'—')}</b>${dup?' • <span class="badge bad">⚠ TRÙNG TÊN với máy khác — kiểm tra kỹ trước khi duyệt</span>':''}</p>
  <p class="muted">Bản Client: <b>${esc(m.client_version||'(chưa báo)')}</b> • Bản MangoMCP trên máy: <b>${esc(m.version||'(chưa báo)')}</b> • Agent nối: <b>${m.agent_connected?'có':'không'}</b> • IP: ${esc(m.last_ip||'—')} • Ping: ${m.ping_ms??'—'} ms • SSH: ${m.ssh_open?'Mở':'Đóng'} • RDP: ${m.rdp_open?'Mở':'Đóng'}</p>
  <p class="muted">Stats lúc: ${fmtTime(m.stats_at)}${m.stats_error? ' • Lỗi stats: '+esc(m.stats_error):''}</p>
  <pre>${esc(JSON.stringify(m.stats||{},null,2))}</pre>
  <label>Scope khi duyệt:
    <select id="scopeProfile">
      <option value="full" ${m.scope_profile==='restricted'?'':'selected'}>Full (mặc định) — toàn bộ tool</option>
      <option value="restricted" ${m.scope_profile==='restricted'?'selected':''}>Restricted — 70 tool thu hẹp (62 cũ + 8 Assist an toàn)</option>
    </select>
  </label>
  <button onclick="machineAct('${esc(id)}','approve')">Duyệt</button>
  <button onclick="machineAct('${esc(id)}','reject')">Từ chối</button>
  <button onclick="machineAct('${esc(id)}','revoke')" class="danger">Thu hồi</button>
  <button onclick="rotateSecret('${esc(id)}')">Xoay secret</button>
  <button onclick="machineAct('${esc(id)}','delete')" class="danger">Xóa máy</button>
  <h4>Scope: ${esc(scopeLabel(m))} (scope thật: ${(m.reported_tools||[]).join(', ')||'(chưa báo)'})</h4>
  <p class="muted">Scope mong muốn (để trống = chưa đặt, dùng scope thật). Nhập JSON, vd: ["mango_status","screenshot"] — [] = cấm hết.</p>
  <textarea id="scopeInput" rows="2" placeholder='["mango_status","screenshot"]'>${esc(m.desired_scope?JSON.stringify(m.desired_scope):'')}</textarea>
  <button class="primary" onclick="setScope('${esc(id)}')">Đặt scope</button>
  <span id="scopeMsg" class="muted"></span>
  <h4>Nâng cấp client</h4>
  <p class="muted">Bản đích hiện tại: ${esc(m.target_version||'(chưa đặt)')} • Trạng thái nâng cấp: ${esc(m.upgrade_status||'(chưa có)')}</p>
  ${(m.version||'').startsWith('0.15.')?'<p><span class="badge bad">⚠ Integrated stack (engine 0.15.x, PC1/PCA): không nâng cấp client zip qua dashboard — server chặn (INTEGRATED_STACK). Chỉ hủy bản đích được.</span></p>':''}
  <input id="upgradeVersion" placeholder="Bản đích (để trống = bản mới nhất cho nền tảng của máy này)">
  <button class="primary" onclick="doUpgrade('${esc(id)}')">Nâng cấp</button>
  <button class="danger" onclick="cancelUpgrade('${esc(id)}')">Hủy bản đích</button>
  <h4>Khởi động lại máy</h4>
  <input id="restartDelay" type="number" value="60" placeholder="Trễ (giây, 0..3600)">
  <button onclick="doRestart('${esc(id)}')">Khởi động lại máy</button>
  <span id="restartMsg" class="muted"></span>
  <h4>Assist 2.3.0 (background / guide / dry-run / stream)</h4>
  <p class="muted">Mode: drive = điều khiển như cũ; background = UIA/AX/AT-SPI không di con trỏ; guide = chỉ chỉ marker; dry_run = xem trước. Hành động gửi/xóa/thanh toán/credential phải xác nhận 2 bước trên máy (assist_confirm).</p>
  <select id="assistMode"><option value="drive">drive</option><option value="background">background</option><option value="guide">guide</option><option value="dry_run">dry_run</option></select>
  <button onclick="assistCall('${esc(id)}','assist_mode_set',{mode:document.getElementById('assistMode').value})">Đặt mode</button>
  <button onclick="assistCall('${esc(id)}','assist_status',{})">Trạng thái</button>
  <button class="danger" onclick="assistCall('${esc(id)}','assist_stop',{reason:'dashboard stop'})">Dừng (stop)</button>
  <button onclick="assistCall('${esc(id)}','latency_metrics',{})">Latency máy</button>
  <button onclick="loadLatency('${esc(id)}')">Latency Server</button>
  <input id="assistCmd" placeholder="Lệnh tức thì: scroll down 3 / click Save / type hello into Name / cuon xuong">
  <button class="primary" onclick="assistCall('${esc(id)}','instant_command',{command:document.getElementById('assistCmd').value})">Chạy lệnh</button>
  <input id="assistTarget" placeholder="Tên phần tử (guide/dry-run/background click)">
  <button onclick="assistCall('${esc(id)}','guide_marker',{name:document.getElementById('assistTarget').value})">Guide</button>
  <button onclick="assistCall('${esc(id)}','dry_run_action',{action:'click',name:document.getElementById('assistTarget').value})">Dry-run click</button>
  <button onclick="assistCall('${esc(id)}','background_action',{action:'click',name:document.getElementById('assistTarget').value})">Background click</button>
  <button onclick="assistStream('${esc(id)}')">Stream: start+poll</button>
  <button onclick="assistCall('${esc(id)}','screen_stream_stop',{})">Stream stop</button>
  <pre id="assistOut" class="hidden"></pre>
  <h4>Gửi 1 lệnh tool</h4>
  <input id="callTool" placeholder="Tên tool (vd: mango_status)">
  <textarea id="callArgs" rows="2" placeholder='Tham số JSON (vd: {})'></textarea>
  <button class="primary" onclick="callTool('${esc(id)}')">Gửi lệnh</button>
  <pre id="callOut" class="hidden"></pre>`;
  el.scrollIntoView({behavior:'smooth', block:'nearest'});
}
function scopeLabel(m){
  // 1.3.3: profile scope lúc duyệt + số tool (desired_scope nếu đã
  // gán, không thì số tool máy tự báo cáo).
  const n=(m.desired_scope?m.desired_scope.length:(m.reported_tools||[]).length);
  const p=m.scope_profile||(m.status==='pending'?'chưa duyệt':'chưa đặt');
  return p+' · '+n+' tool';
}
async function machineAct(id, action){
  if(action==='delete' && !confirm('Xóa máy này khỏi Server?')) return;
  let body='{}';
  if(action==='approve'){
    const sel=document.getElementById('scopeProfile');
    body=JSON.stringify({scope_profile: sel?sel.value:'full'});
  }
  await api('/api/machines/'+id+'/'+action,{method:'POST',body}); loadOverview(); showMachine(id);
}
async function rotateSecret(id){
  const r=await api('/api/machines/'+id+'/rotate-secret',{method:'POST',body:'{}'});
  alert('Secret mới (chỉ hiện 1 lần này, lưu lại ngay):\n'+r.secret);
  loadOverview();
}
async function callTool(id){
  const tool=document.getElementById('callTool').value.trim();
  let args={}; try{ args=JSON.parse(document.getElementById('callArgs').value||'{}'); }catch(e){ alert('Tham số không phải JSON hợp lệ'); return; }
  const out=document.getElementById('callOut'); out.classList.remove('hidden');
  try{ const r=await api('/api/machines/'+id+'/call',{method:'POST',body:JSON.stringify({tool,args})}); out.textContent=JSON.stringify(r.result,null,2); }
  catch(e){ out.textContent='Lỗi: '+e.message; }
  loadOverview();
}
async function assistCall(id, tool, args){
  const out=document.getElementById('assistOut'); out.classList.remove('hidden');
  try{ const r=await api('/api/machines/'+id+'/call',{method:'POST',body:JSON.stringify({tool,args})}); out.textContent=JSON.stringify(r.result,null,2).slice(0,8000); }
  catch(e){ out.textContent='Lỗi: '+e.message; }
}
async function assistStream(id){
  const out=document.getElementById('assistOut'); out.classList.remove('hidden');
  try{
    const r=await api('/api/machines/'+id+'/call',{method:'POST',body:JSON.stringify({tool:'screen_stream_start',args:{max_width:960}})});
    const txt=((r.result||{}).content||[]).map(c=>c.text||'').join('');
    let sid=''; try{ sid=JSON.parse(txt).stream_id||''; }catch(e){}
    const p=await api('/api/machines/'+id+'/call',{method:'POST',body:JSON.stringify({tool:'screen_stream_poll',args:{stream_id:sid}})});
    out.textContent=('stream '+sid+'\n'+JSON.stringify(p.result,null,2)).slice(0,8000);
  }catch(e){ out.textContent='Lỗi: '+e.message; }
}
async function loadLatency(id){
  const out=document.getElementById('assistOut'); out.classList.remove('hidden');
  try{ const d=await api('/api/latency?machine_id='+encodeURIComponent(id)+'&limit=20'); out.textContent=JSON.stringify(d,null,2).slice(0,8000); }
  catch(e){ out.textContent='Lỗi: '+e.message; }
}
let TOKENS=[], OAUTH_CLIENTS=[];
const TOOL_GROUPS=['read','control','files','admin'];
function groupChecks(prefix, selected){
  return TOOL_GROUPS.map(g=>`<label style="display:inline-block;margin-right:12px"><input type="checkbox" id="${prefix}_${g}" ${selected.includes(g)?'checked':''} style="width:auto"> ${g}</label>`).join('');
}
function readGroups(prefix){ return TOOL_GROUPS.filter(g=>document.getElementById(prefix+'_'+g).checked); }
function splitList(v){ return v.split(',').map(x=>x.trim()).filter(Boolean); }
function editToken(id){
  const t=TOKENS.find(x=>x.id===id); if(!t) return;
  document.getElementById('tokEdit').innerHTML=
    `<h3>Sửa quyền token: ${esc(t.name)}</h3>
     <input id="tokEditName" value="${esc(t.name)}" placeholder="Tên Agent">
     <input id="tokEditMachines" value="${esc(t.machines.join(','))}" placeholder="Máy được chạm: * hoặc machine_id, cách nhau bằng dấu phẩy">
     <p>Nhóm tool: ${groupChecks('tokEditGroup', t.tool_groups)}</p>
     <button class="primary" onclick="saveTokenEdit('${esc(t.id)}')">Lưu quyền mới</button>
     <button onclick="document.getElementById('tokEdit').innerHTML=''">Hủy</button>
     <p class="muted">Quyền mới có hiệu lực ngay, token cũ giữ nguyên.</p>
     <p id="tokEditErr" style="color:#fca5a5"></p>`;
}
async function saveTokenEdit(id){
  const body={name:document.getElementById('tokEditName').value,
    machines:splitList(document.getElementById('tokEditMachines').value),
    tool_groups:readGroups('tokEditGroup')};
  try{
    await api('/api/agent-tokens/'+id+'/update',{method:'POST',body:JSON.stringify(body)});
    document.getElementById('tokEdit').innerHTML=''; loadTokens();
  }catch(e){ document.getElementById('tokEditErr').textContent='Lỗi: '+e.message; }
}
function editOAuth(id){
  const c=OAUTH_CLIENTS.find(x=>x.client_id===id); if(!c) return;
  document.getElementById('oauthEdit').innerHTML=
    `<h3>Sửa quyền OAuth client: ${esc(c.name)}</h3>
     <input id="oauthEditName" value="${esc(c.name)}" placeholder="Tên client">
     <input id="oauthEditMachines" value="${esc(c.machines.join(','))}" placeholder="Máy được chạm: * hoặc machine_id, cách nhau bằng dấu phẩy">
     <p>Nhóm tool: ${groupChecks('oauthEditGroup', c.tool_groups)}</p>
     <input id="oauthEditRedirects" value="${esc(c.redirect_uris.join(','))}" placeholder="Redirect URI, cách nhau bằng dấu phẩy">
     <button class="primary" onclick="saveOAuthEdit('${esc(c.client_id)}')">Lưu quyền mới</button>
     <button onclick="document.getElementById('oauthEdit').innerHTML=''">Hủy</button>
     <p class="muted">Quyền mới có hiệu lực ngay cho cả token Gemini đang dùng, không cần đăng ký lại. Secret giữ nguyên.</p>
     <p id="oauthEditErr" style="color:#fca5a5"></p>`;
}
async function saveOAuthEdit(id){
  const body={name:document.getElementById('oauthEditName').value,
    machines:splitList(document.getElementById('oauthEditMachines').value),
    tool_groups:readGroups('oauthEditGroup'),
    redirect_uris:splitList(document.getElementById('oauthEditRedirects').value)};
  try{
    await api('/api/oauth-clients/'+id+'/update',{method:'POST',body:JSON.stringify(body)});
    document.getElementById('oauthEdit').innerHTML=''; loadOAuth();
  }catch(e){ document.getElementById('oauthEditErr').textContent='Lỗi: '+e.message; }
}
async function loadTokens(){
  try{ const d=await api('/api/agent-tokens'); TOKENS=d.tokens;
    document.getElementById('tokList').innerHTML='<table><tr><th>Tên</th><th>ID</th><th>Máy</th><th>Nhóm tool</th><th>Bật</th><th></th></tr>'+
    d.tokens.map(t=>`<tr><td>${esc(t.name)}</td><td><code>${esc(t.id)}</code></td><td>${esc(t.machines.join(','))}</td><td>${esc(t.tool_groups.join(','))}</td><td>${t.enabled?'có':'không'}</td>
    <td><button onclick="editToken('${esc(t.id)}')">Sửa quyền</button>
    <button onclick="tokAct('${esc(t.id)}','${t.enabled?'disable':'enable'}')">${t.enabled?'Tắt':'Bật'}</button>
    <button onclick="tokAct('${esc(t.id)}','delete')" class="danger">Xóa</button></td></tr>`).join('')+'</table>';
  }catch(e){}
}
async function createToken(){
  const name=document.getElementById('tokName').value||'agent';
  const machines=document.getElementById('tokMachines').value.split(',').map(s=>s.trim()).filter(Boolean);
  const groups=document.getElementById('tokGroups').value.split(',').map(s=>s.trim()).filter(Boolean);
  const r=await api('/api/agent-tokens',{method:'POST',body:JSON.stringify({name,machines:machines.length?machines:['*'],tool_groups:groups.length?groups:['read']})});
  const out=document.getElementById('tokOut'); out.classList.remove('hidden');
  out.textContent='Token Agent mới (chỉ hiện 1 lần này, lưu lại ngay):\n'+r.token;
  loadTokens();
}
async function tokAct(id, action){
  if(action==='delete' && !confirm('Xóa token này?')) return;
  await api('/api/agent-tokens/'+id+'/'+action,{method:'POST',body:'{}'}); loadTokens();
}
async function loadOAuth(){
  try{ const d=await api('/api/oauth-clients'); OAUTH_CLIENTS=d.clients;
    document.getElementById('oauthEndpoints').textContent=
      'MCP Server URL: '+d.mcp_url+'\nAuthorization URL: '+d.authorize_url+'\nToken URL: '+d.token_url+
      '\nMetadata: '+d.metadata_url+'\nURL công khai: '+d.public_base_url;
    document.getElementById('oauthBaseUrl').value=d.public_base_url;
    document.getElementById('oauthList').innerHTML='<table><tr><th>Tên</th><th>Client ID</th><th>Loại</th><th>Máy</th><th>Nhóm tool</th><th>Bật</th><th></th></tr>'+
    d.clients.map(c=>`<tr><td>${esc(c.name)}</td><td><code>${esc(c.client_id)}</code></td><td>${c.dynamic?'đăng ký động':'đăng ký tay'}</td><td>${esc(c.machines.join(',')||'(chọn lúc xác nhận)')}</td><td>${esc(c.tool_groups.join(',')||'(chọn lúc xác nhận)')}</td><td>${c.enabled?'có':'không'}</td>
    <td><button onclick="editOAuth('${esc(c.client_id)}')">Sửa quyền</button>
    <button onclick="oauthAct('${esc(c.client_id)}','${c.enabled?'disable':'enable'}')">${c.enabled?'Tắt':'Bật'}</button>
    ${c.token_endpoint_auth_method!=='none'?`<button onclick="oauthAct('${esc(c.client_id)}','rotate-secret')">Xoay secret</button>`:''}
    <button onclick="oauthAct('${esc(c.client_id)}','delete')" class="danger">Xóa</button></td></tr>`).join('')+'</table>';
  }catch(e){}
}
async function createOAuthClient(){
  const name=document.getElementById('oauthName').value||'gemini';
  const machines=document.getElementById('oauthMachines').value.split(',').map(s=>s.trim()).filter(Boolean);
  const groups=document.getElementById('oauthGroups').value.split(',').map(s=>s.trim()).filter(Boolean);
  const redirects=document.getElementById('oauthRedirects').value.split(',').map(s=>s.trim()).filter(Boolean);
  const r=await api('/api/oauth-clients',{method:'POST',body:JSON.stringify({name,machines,tool_groups:groups.length?groups:['read'],redirect_uris:redirects})});
  const out=document.getElementById('oauthOut'); out.classList.remove('hidden');
  out.textContent='OAuth client mới — client ID + secret (secret chỉ hiện 1 lần này, lưu lại ngay, dán vào Gemini):\nClient ID: '+r.client_id+'\nClient Secret: '+r.client_secret;
  loadOAuth();
}
async function oauthAct(id, action){
  if(action==='delete' && !confirm('Xóa OAuth client này? Token của nó sẽ hết hiệu lực ngay.')) return;
  const r=await api('/api/oauth-clients/'+id+'/'+action,{method:'POST',body:'{}'});
  if(action==='rotate-secret' && r.client_secret){
    const out=document.getElementById('oauthOut'); out.classList.remove('hidden');
    out.textContent='Secret mới (chỉ hiện 1 lần này, lưu lại ngay):\n'+r.client_secret;
  }
  loadOAuth();
}
async function saveOAuthBaseUrl(){
  const url=document.getElementById('oauthBaseUrl').value;
  const r=await api('/api/oauth-settings',{method:'POST',body:JSON.stringify({public_base_url:url})});
  alert('Đã lưu URL công khai: '+r.public_base_url); loadOAuth();
}
async function loadConfig(){
  try{ const c=await api('/api/config');
    document.getElementById('configOut').textContent=JSON.stringify(c,null,2);
    loadPackages();
  }catch(e){}
}
// ----- Tab Quản lý Server + Tải về (port từ live 1.2.3) -----
async function loadServerInfo(){
  const el=document.getElementById('serverInfo'); if(!el) return;
  try{ const c=await api('/api/config');
    el.textContent='Phiên bản '+c.version+' • Thư mục dữ liệu: '+c.data_dir+' • Máy: '+c.machines_total+' (online '+c.machines_online+', chờ duyệt '+c.machines_pending+') • Uptime: '+Math.floor(c.uptime_seconds/60)+' phút.';
  }catch(e){ el.textContent='Lỗi tải thông tin Server: '+e.message; }
}
function fmtSize(n){ if(n==null) return '—'; if(n<1024) return n+' B'; if(n<1024*1024) return (n/1024).toFixed(1)+' KB'; return (n/1024/1024).toFixed(1)+' MB'; }
function dlCard(title, sub, file){
  if(!file) return `<div class="card"><h3>${title}</h3><p class="muted">${sub}</p><p class="muted">Chưa có file.</p></div>`;
  const label=file.version?('Phiên bản <b>'+esc(file.version)+'</b> • '):'';
  return `<div class="card"><h3>${title}</h3><p class="muted">${sub}</p>
  <p>${label}File: <code>${esc(file.filename||file.name)}</code> • ${fmtSize(file.size)}<br>SHA-256: <code>${esc(file.sha256||'')}</code>${file.note?'<br>Ghi chú: '+esc(file.note):''}</p>
  <button class="primary" onclick="window.location='${esc(file.download_url)}'">Tải về</button></div>`;
}
async function loadDownloads(){
  const el=document.getElementById('dlBody'); if(!el) return;
  try{
    const d=await api('/api/downloads');
    const insts=d.installers||[];
    const byKind=k=>insts.filter(i=>i.kind===k);
    const instCard=(list,title,sub)=>{
      if(!list.length) return `<div class="card"><h3>${title}</h3><p class="muted">${sub}</p><p class="muted">Chưa có file — upload ở dưới sau khi build xong.</p></div>`;
      return list.map(f=>`<div class="card"><h3>${title} — ${esc(f.name)}</h3><p class="muted">${sub}</p>
      <p>File: <code>${esc(f.name)}</code> • ${fmtSize(f.size)}<br>SHA-256: <code>${esc(f.sha256||'')}</code>${f.note?'<br>Ghi chú: '+esc(f.note):''}</p>
      <button class="primary" onclick="window.location='${esc(f.download_url)}'">Tải về</button>
      <button onclick="deleteInstaller('${esc(f.name)}')" class="danger">Xóa</button></div>`).join('');
    };
    el.innerHTML =
      dlCard('Android — MangoClient APK','App Android, cài trực tiếp trên điện thoại.', d.android) +
      instCard(byKind('client'),'Client Windows','File cài đặt Setup .exe cho máy Windows (bản chuẩn và bản CustomHost).') +
      dlCard('Windows — Gói client (nâng cấp)','Gói .zip dùng để nâng cấp máy đã cài (không phải file cài đặt mới).', d.windows_package) +
      instCard(byKind('client-linux'),'Client Linux','File cài đặt Linux (.tar.gz / .sh).') +
      dlCard('Linux — Gói client (nâng cấp)','Gói .zip Linux dùng để nâng cấp máy đã cài.', d.linux_package) +
      instCard(byKind('client-macos'),'Client macOS','File cài đặt macOS (.zip / .tar.gz).') +
      dlCard('macOS — Gói client (nâng cấp)','Gói .zip macOS dùng để nâng cấp máy đã cài.', d.macos_package) +
      instCard(byKind('server'),'Server','File cài đặt Server (Windows .exe / .zip, Linux .tar.gz / install_server.sh).') +
      instCard(byKind('other'),'File khác','');
  }catch(e){ el.innerHTML='<p class="muted">Lỗi tải danh sách: '+esc(e.message)+'</p>'; }
}
async function uploadInstaller(){
  const file=document.getElementById('instFile').files[0];
  const msg=document.getElementById('instMsg');
  if(!file){ msg.style.color='#fca5a5'; msg.textContent='Chọn file .exe / .zip / .apk / .tar.gz / .sh / .deb trước.'; return; }
  const fd=new FormData();
  fd.append('kind',document.getElementById('instKind').value);
  fd.append('note',document.getElementById('instNote').value);
  fd.append('file',file);
  try{
    const r=await fetch('/api/installers',{method:'POST',headers:{'X-CSRF-Token': CSRF||readCsrfCookie()},body:fd});
    const t=await r.json().catch(()=>({}));
    if(!r.ok) throw new Error(t.error||('HTTP '+r.status));
    msg.style.color='#22c55e'; msg.textContent='Đã upload '+t.installer.name+'.'; loadDownloads();
  }catch(e){ msg.style.color='#fca5a5'; msg.textContent='Lỗi: '+e.message; }
}
async function deleteInstaller(name){
  if(!confirm('Xóa file cài đặt '+name+'?')) return;
  try{ await api('/api/installers/'+encodeURIComponent(name),{method:'DELETE'}); loadDownloads(); }
  catch(e){ alert('Lỗi: '+e.message); }
}
function downloadRegistryBackup(){ window.location='/api/backup/registry'; }
async function restoreRegistry(){
  const f=document.getElementById('restoreFile').files[0];
  const msg=document.getElementById('restoreMsg');
  if(!f){ msg.style.color='#fca5a5'; msg.textContent='Chọn file registry.json trước.'; return; }
  if(!confirm('Sẽ thay toàn bộ danh sách máy bằng file này. Registry hiện tại sẽ được sao lưu trước.')) return;
  const fd=new FormData(); fd.append('file',f);
  try{
    const r=await fetch('/api/server/registry/restore',{method:'POST',headers:{'X-CSRF-Token': CSRF||readCsrfCookie()},body:fd});
    const t=await r.json().catch(()=>({}));
    if(!r.ok) throw new Error(t.error||('HTTP '+r.status));
    msg.style.color='#22c55e';
    msg.textContent='Đã khôi phục '+t.restored_count+' máy. File sao lưu: '+t.backup_file+'.';
    loadOverview();
  }catch(e){ msg.style.color='#fca5a5'; msg.textContent='Lỗi: '+e.message; }
}
async function loadSnapshots(){
  const el=document.getElementById('snapList'); if(!el) return;
  try{
    const d=await api('/api/snapshots');
    if(!(d.snapshots||[]).length){ el.innerHTML='<p class="muted">Chưa có snapshot nào. Thư mục: '+esc(d.snapshots_dir)+'</p>'; return; }
    el.innerHTML='<table><tr><th>Snapshot</th><th>Tạo lúc</th><th>Bản Server</th><th>File / dung lượng</th><th>Máy / token</th><th>Trạng thái</th><th></th></tr>'+
    d.snapshots.map(s=>{ const c=s.counts||{}; return `<tr><td><code>${esc(s.id)}</code><br><span class="muted">${esc(s.name||'')}</span></td><td>${esc(s.created_at||'')}</td><td>${esc(s.server_version||'')}</td><td>${s.file_count||0} file<br>${fmtSize(s.total_bytes)}</td><td>${c.machines??'—'} máy (${c.machines_approved??'—'} duyệt)<br>${c.agent_tokens??'—'} token, ${c.oauth_clients??'—'} OAuth</td><td>${s.valid?'<span class="badge approved">hợp lệ</span>':'<span class="badge revoked">lỗi</span><br><span class="muted">'+esc(s.error||'')+'</span>'}</td><td><button onclick="window.location='/api/snapshots/${encodeURIComponent(s.id)}/export'">Export</button> <button class="danger" onclick="restoreSnapshot('${esc(s.id)}')">Restore</button> <button onclick="deleteSnapshot('${esc(s.id)}')">Xóa</button></td></tr>`; }).join('')+'</table><p class="muted">Thư mục: '+esc(d.snapshots_dir)+'</p>';
  }catch(e){ el.innerHTML='<p class="muted">Lỗi tải snapshot: '+esc(e.message)+'</p>'; }
}
async function createSnapshot(){
  const msg=document.getElementById('snapMsg');
  const name=document.getElementById('snapName').value.trim();
  msg.textContent='Đang tạo snapshot (copy code + dữ liệu + gói/file cài đặt)…';
  try{ const r=await api('/api/snapshots',{method:'POST',body:JSON.stringify({name})});
    msg.style.color='#22c55e'; msg.textContent='Đã tạo snapshot '+r.snapshot.id+' ('+r.snapshot.file_count+' file, '+fmtSize(r.snapshot.total_bytes)+').'; loadSnapshots();
  }catch(e){ msg.style.color='#fca5a5'; msg.textContent='Lỗi: '+e.message; }
}
async function restoreSnapshot(id){
  const typed=prompt('Restore sẽ thay TOÀN BỘ code + dữ liệu Server bằng snapshot này (tự tạo snapshot dự phòng trước, Server dừng rồi chạy lại). Gõ đúng id để xác nhận:\n'+id);
  if(typed!==id){ if(typed!==null) alert('Id không khớp, đã hủy restore.'); return; }
  const msg=document.getElementById('snapMsg');
  try{ const r=await api('/api/snapshots/'+encodeURIComponent(id)+'/restore',{method:'POST',body:JSON.stringify({confirm:true,confirm_id:id})});
    msg.style.color='#22c55e'; msg.textContent='Đang restore '+r.restoring+' (snapshot dự phòng: '+r.pre_snapshot+'). Server sẽ dừng rồi chạy lại; chờ ~30 giây rồi tải lại trang.';
    setTimeout(()=>location.reload(), 30000);
  }catch(e){ msg.style.color='#fca5a5'; msg.textContent='Restore bị từ chối: '+e.message; }
}
async function deleteSnapshot(id){
  const typed=prompt('Xóa vĩnh viễn snapshot này? Gõ đúng id để xác nhận:\n'+id);
  if(typed!==id){ if(typed!==null) alert('Id không khớp, đã hủy xóa.'); return; }
  try{ await api('/api/snapshots/'+encodeURIComponent(id)+'/delete',{method:'POST',body:JSON.stringify({confirm_id:id})}); loadSnapshots(); }
  catch(e){ alert('Lỗi: '+e.message); }
}
async function restartServer(){
  if(!confirm('Khởi động lại Server ngay? Các máy sẽ tự nối lại sau ~15 giây.')) return;
  const msg=document.getElementById('restartMsg');
  try{
    await api('/api/server/restart',{method:'POST',body:'{}'});
    msg.style.color='#22c55e';
    msg.textContent='Server đang khởi động lại, chờ ~15 giây rồi trang sẽ tự tải lại.';
    setTimeout(()=>location.reload(), 15000);
  }catch(e){ msg.style.color='#fca5a5'; msg.textContent='Lỗi: '+e.message; }
}
async function loadServerLogs(){
  const out=document.getElementById('serverLogOut');
  if(!out) return;
  const n=document.getElementById('logLines').value;
  try{
    const d=await api('/api/server/logs?lines='+encodeURIComponent(n));
    if(!d.exists){ out.textContent='Không tìm thấy file log: '+d.path; return; }
    out.textContent=(d.lines||[]).join('\n')||'(Không có log)';
  }catch(e){ out.textContent='Lỗi: '+e.message; }
}
async function changePassword(){
  const cur=document.getElementById('pwCurrent').value;
  const n1=document.getElementById('pwNew1').value, n2=document.getElementById('pwNew2').value;
  const msg=document.getElementById('configMsg');
  if(n1!==n2){ msg.style.color='#fca5a5'; msg.textContent='Hai lần nhập mật khẩu mới khác nhau.'; return; }
  try{ await api('/api/config/change-password',{method:'POST',body:JSON.stringify({current_password:cur,new_password:n1})}); msg.style.color='#22c55e'; msg.textContent='Đã đổi mật khẩu quản trị.'; }
  catch(e){ msg.style.color='#fca5a5'; msg.textContent='Lỗi: '+e.message; }
}
async function loadPackages(){
  try{ const d=await api('/api/packages');
    document.getElementById('pkgList').innerHTML='<table><tr><th>Phiên bản</th><th>File</th><th>Kích thước</th><th>SHA-256</th><th>Khởi động lại</th><th>Ghi chú</th><th></th></tr>'+
    d.packages.map(p=>`<tr><td>${esc(p.version)}</td><td>${esc(p.filename)}</td><td>${p.size}</td><td><code>${esc(String(p.sha256).slice(0,16))}…</code></td><td>${p.requires_restart?'có':'không'}</td><td>${esc(p.note||'')}</td><td><button onclick="deletePackage('${esc(p.version)}')" class="danger">Xóa</button></td></tr>`).join('')+'</table>';
  }catch(e){}
}
async function uploadPackage(){
  const version=document.getElementById('pkgVersion').value.trim();
  const file=document.getElementById('pkgFile').files[0];
  if(!version||!file){ alert('Nhập phiên bản và chọn file zip.'); return; }
  const fd=new FormData();
  fd.append('version',version); fd.append('note',document.getElementById('pkgNote').value);
  fd.append('requires_restart',document.getElementById('pkgRestart').checked?'true':'false');
  fd.append('file',file);
  // 1.2.2: upload gói cũng là POST nên cần CSRF token.
  const r=await fetch('/api/packages',{method:'POST',body:fd,headers:{'X-CSRF-Token':CSRF||readCsrfCookie()}});
  if(!r.ok){ const t=await r.json().catch(()=>({})); alert('Upload lỗi: '+(t.error||r.status)); return; }
  alert('Đã upload gói '+version+'.'); loadPackages();
}
async function deletePackage(version){
  if(!confirm('Xóa gói '+version+'?')) return;
  try{ await api('/api/packages/'+encodeURIComponent(version),{method:'DELETE'}); loadPackages(); }
  catch(e){ alert('Lỗi: '+e.message); }
}
async function setScope(id){
  let scope; try{ scope=JSON.parse(document.getElementById('scopeInput').value||'null'); }catch(e){ alert('Scope không phải JSON hợp lệ'); return; }
  if(scope===null){ alert('Nhập danh sách tool JSON (vd: ["mango_status"]) hoặc [] để cấm hết.'); return; }
  const msg=document.getElementById('scopeMsg');
  try{ const r=await api('/api/machines/'+id+'/scope',{method:'POST',body:JSON.stringify({desired_scope:scope})}); msg.textContent='Đã đặt scope'+(r.sent?' (đã gửi tới máy ngay).':' (máy offline, sẽ áp dụng khi nối lại).'); loadOverview(); }
  catch(e){ msg.textContent='Lỗi: '+e.message; }
}
async function doUpgrade(id){
  const v=document.getElementById('upgradeVersion').value.trim();
  // 1.2.2: đẩy bản mới chạy mã với quyền SYSTEM trên máy — hỏi lại
  // admin trước khi đẩy (server cũng yêu cầu confirm:true).
  // 1.4.2: để trống = bản mới nhất ĐÚNG nền tảng của máy; gói sai
  // nền tảng / máy integrated 0.15 bị server chặn.
  if(!confirm('Đẩy bản '+(v||'mới nhất cho nền tảng của máy này')+' lên máy này? Máy sẽ tự tải gói về và chạy mã với quyền SYSTEM. Chỉ đẩy khi chắc chắn gói đáng tin.')) return;
  try{ const r=await api('/api/machines/'+id+'/upgrade',{method:'POST',body:JSON.stringify({target_version:v||null,confirm:true})}); alert('Đã đặt bản đích '+r.target_version+(r.platform?' ('+r.platform+')':'')+(r.sent?' (đã gửi tới máy ngay).':' (máy offline, sẽ nhận khi nối lại).')); showMachine(id); }
  catch(e){ alert('Lỗi: '+e.message); }
}
async function cancelUpgrade(id){
  // 1.4.1/1.4.2: hủy target đang chờ (dừng crash loop nâng cấp).
  if(!confirm('Hủy bản đích nâng cấp đang chờ của máy này?')) return;
  try{ await api('/api/machines/'+id+'/upgrade',{method:'POST',body:JSON.stringify({cancel:true,confirm:true})}); alert('Đã hủy bản đích.'); showMachine(id); }
  catch(e){ alert('Lỗi: '+e.message); }
}
async function doRestart(id){
  const delay=parseInt(document.getElementById('restartDelay').value||'60',10);
  if(!confirm('Khởi động lại máy sau '+delay+' giây?')) return;
  const msg=document.getElementById('restartMsg');
  try{ const r=await api('/api/machines/'+id+'/restart',{method:'POST',body:JSON.stringify({delay_seconds:delay})}); msg.textContent=r.sent?'Đã gửi lệnh khởi động lại.':'Máy offline, chưa gửi được.'; }
  catch(e){ msg.textContent='Lỗi: '+e.message; }
}
async function loadAudit(){
  try{ const d=await api('/api/audit?limit=200');
    document.getElementById('auditOut').textContent=d.entries.map(e=>JSON.stringify(e)).join('\n');
  }catch(e){}
}
(async()=>{ try{ await api('/api/status'); showApp(); startAutoRefresh(); loadAll(); }catch(e){ showLogin(); } })();
</script>
</body>
</html>

"""


def dashboard_page(request):
    return HTMLResponse(DASHBOARD_HTML)


def redirect_root(request):
    return RedirectResponse("/dashboard")
