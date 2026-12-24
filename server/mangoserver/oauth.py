"""OAuth 2.0 / OAuth 2.1 authorization server cho Mango Server 1.3.0.

Mục đích: để Gemini (và mọi MCP client chuẩn) add được Mango Server làm
MCP server. Gemini từ chối bearer token tĩnh và bắt buộc OAuth với
client ID + client secret — form "Cài đặt bổ sung" của Gemini hỏi đúng
2 trường đó, cộng Authorization URL + Token URL.

Chuẩn áp dụng (theo MCP Authorization spec 2025-06-18):
- OAuth 2.1: authorization code grant + PKCE S256 (bắt buộc, không
  nhận `plain`), redirect URI phải khớp chính xác với giá trị đã đăng ký.
- RFC 8414: metadata của authorization server tại
  `/.well-known/oauth-authorization-server`.
- RFC 9728: metadata của protected resource tại
  `/.well-known/oauth-protected-resource` (và `/mcp` sau nó); MCP
  endpoint trả 401 kèm header `WWW-Authenticate` trỏ tới metadata này.
- RFC 7591: đăng ký client động (Dynamic Client Registration) — Gemini
  thử đăng ký động trước, nếu thất bại mới hỏi client ID/secret đã đăng
  ký tay (đúng flow trong ảnh sếp Jun gửi).
- RFC 8707: tham số `resource` — client MCP phải gửi kèm trong authorize
  + token request; server kiểm tra audience khớp URL MCP công khai.
- RFC 7009: thu hồi token (`/oauth/revoke`).

Mô hình quyền (tái dùng mô hình token Agent hiện có):
- Mỗi OAuth client gắn với 1 tập máy + nhóm tool (như token Agent).
  Client đăng ký tay qua dashboard: admin đặt sẵn máy + nhóm tool.
  Client đăng ký động (Gemini tự đăng ký): chưa gắn máy nào — admin
  chọn máy + nhóm tool trên trang xác nhận (consent) lúc đăng nhập.
- Access token hết hạn sau 1 giờ, refresh token sau 30 ngày và được
  xoay (refresh token cũ vô hiệu ngay sau khi dùng — OAuth 2.1 bắt
  buộc với public client, áp dụng cho mọi client ở đây).
- Secret của OAuth client chỉ hiện 1 lần lúc tạo, lưu dạng hash scrypt
  như mật khẩu admin (không lưu thô). Token/code chỉ lưu dạng SHA-256.
- MCP endpoint chấp nhận cả 2 loại token: bearer agent token cũ
  (không phá máy đang chạy) + OAuth access token.

Redirect URI (Gemini): Gemini dùng redirect URI riêng theo từng tài
khoản Google (`https://oauth-redirect.googleusercontent.com/r/...`)
và bản Enterprise dùng `https://vertexaisearch.cloud.google.com/oauth-redirect`.
Cả hai đều được chấp nhận sẵn (chúng thuộc về Google, và code vẫn vô
dụng nếu không có PKCE verifier + client authentication), ngoài ra còn
chấp nhận redirect URI đã đăng ký chính xác và loopback localhost.
"""
import base64
import hashlib
import hmac
import json
import re
import time
from urllib.parse import parse_qs, urlencode, urlparse

from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

from . import toolgroups
from .security import hash_password, new_token, sha256, verify_password

DEFAULT_PUBLIC_BASE_URL = "https://your-server.example.com"
ACCESS_TOKEN_TTL_SECONDS = 3600          # access token hết hạn sau 1 giờ
REFRESH_TOKEN_TTL_SECONDS = 30 * 24 * 3600  # refresh token hết hạn sau 30 ngày
AUTH_CODE_TTL_SECONDS = 600              # authorization code hết hạn sau 10 phút
MAX_DYNAMIC_CLIENTS = 100                # tối đa client đăng ký động
MAX_REDIRECT_URIS_PER_CLIENT = 20
# Gemini gui state rat dai (>1024 ky tu, loi "state qua dai" 2026-12-15).
# state la chuoi mo (opaque) server chi echo lai trong redirect, khong
# luu tru; gioi han 16K van chan duoc lam dung/header phinh to ma du
# cho state cua Gemini.
MAX_STATE_LENGTH = 16384

GOOGLE_OAUTH_REDIRECT_HOST = "oauth-redirect.googleusercontent.com"
VERTEX_OAUTH_REDIRECT = "https://vertexaisearch.cloud.google.com/oauth-redirect"
CLAUDE_OAUTH_REDIRECT = "https://claude.ai/api/mcp/auth_callback"

TOOL_GROUP_SCOPES = ("read", "control", "files", "admin")
OAUTH_SCOPES = TOOL_GROUP_SCOPES + ("offline_access",)


def _now() -> int:
    return int(time.time())


# ----- Scope: ánh xạ scope OAuth <-> nhóm tool -----
def normalize_scopes(raw):
    """Chuẩn hóa scope yêu cầu về danh sách nhóm tool.

    Chấp nhận chuỗi ("read control", "mcp:read,mcp:control") hoặc list.
    Trả list theo thứ tự chuẩn (read, control, files, admin), bỏ trùng
    và bỏ scope lạ; trả [] nếu không còn scope hợp lệ nào."""
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = re.split(r"[\s,]+", raw.strip())
    elif isinstance(raw, (list, tuple)):
        parts = [str(x) for x in raw]
    else:
        return []
    out = []
    for part in parts:
        part = part.strip().lower()
        if part.startswith("mcp:"):
            part = part[4:]
        if part in TOOL_GROUP_SCOPES and part not in out:
            out.append(part)
    order = {name: i for i, name in enumerate(TOOL_GROUP_SCOPES)}
    return sorted(out, key=lambda name: order[name])


def normalize_oauth_scopes(raw):
    """Scope OAuth gồm nhóm tool + offline_access (Claude xin refresh
    token bằng scope này; nó không phải nhóm tool)."""
    groups = normalize_scopes(raw)
    if isinstance(raw, str):
        parts = re.split(r"[\s,]+", raw.strip().lower())
    elif isinstance(raw, (list, tuple)):
        parts = [str(x).strip().lower() for x in raw]
    else:
        parts = []
    return groups + (["offline_access"] if "offline_access" in parts else [])


def scopes_to_str(scopes) -> str:
    return " ".join(normalize_oauth_scopes(scopes))


# ----- Redirect URI -----
def _is_loopback_uri(parsed) -> bool:
    return (parsed.scheme == "http"
            and parsed.hostname in ("127.0.0.1", "localhost", "::1")
            and not parsed.fragment)


def _is_google_redirect_uri(uri: str) -> bool:
    """Redirect URI của Gemini: theo từng tài khoản Google, hoặc của
    Gemini Enterprise. Cả hai đều thuộc về Google nên chấp nhận sẵn
    (code vẫn vô dụng nếu không có PKCE verifier)."""
    if uri == VERTEX_OAUTH_REDIRECT:
        return True
    try:
        parsed = urlparse(uri)
    except Exception:
        return False
    if parsed.scheme != "https":
        return False
    if parsed.hostname != GOOGLE_OAUTH_REDIRECT_HOST:
        return False
    if parsed.fragment:
        return False
    # /r/<1 đoạn, không chứa "/" thêm>
    return bool(re.fullmatch(r"/r/[^/]+", parsed.path or ""))


def is_allowed_redirect_uri(uri: str, registered) -> bool:
    """Redirect URI có được phép không: khớp chính xác với 1 URI đã đăng
    ký, hoặc là redirect URI của Gemini, hoặc là loopback localhost.
    URI nào khác (kể cả http thường) đều bị từ chối — chống open redirect."""
    if not uri or not isinstance(uri, str) or len(uri) > 2048:
        return False
    if uri in (registered or []):
        return True
    if uri == CLAUDE_OAUTH_REDIRECT:
        return True
    if _is_google_redirect_uri(uri):
        return True
    try:
        parsed = urlparse(uri)
    except Exception:
        return False
    if parsed.fragment:
        return False
    if parsed.scheme == "https" and parsed.hostname:
        # URI https bất kỳ KHÔNG tự động được phép — phải đăng ký trước.
        return False
    return _is_loopback_uri(parsed)


def validate_redirect_uris(uris):
    """Kiểm tra danh sách redirect URI lúc tạo client: mỗi URI phải là
    https (hoặc loopback), không fragment, tối đa 20 URI. URI của Gemini
    được chấp nhận sẵn. Trả (ok, message)."""
    if not isinstance(uris, list):
        return False, "redirect_uris phai la danh sach"
    if len(uris) > MAX_REDIRECT_URIS_PER_CLIENT:
        return False, f"Toi da {MAX_REDIRECT_URIS_PER_CLIENT} redirect URI"
    for uri in uris:
        if not isinstance(uri, str) or not uri:
            return False, "redirect_uri khong hop le"
        try:
            parsed = urlparse(uri)
        except Exception:
            return False, f"redirect_uri khong hop le: {uri}"
        if parsed.fragment:
            return False, f"redirect_uri khong duoc co fragment: {uri}"
        if uri == CLAUDE_OAUTH_REDIRECT or _is_google_redirect_uri(uri) \
                or _is_loopback_uri(parsed):
            continue
        if parsed.scheme != "https" or not parsed.hostname:
            return False, (f"redirect_uri phai la https (hoac loopback): {uri}")
    return True, ""


# ----- PKCE (S256, bắt buộc theo OAuth 2.1) -----
def pkce_challenge_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def valid_pkce_pair(verifier: str, challenge: str) -> bool:
    if not verifier or not challenge:
        return False
    if not 43 <= len(verifier) <= 128:
        return False
    if not re.fullmatch(r"[A-Za-z0-9\-._~]+", verifier):
        return False
    return hmac.compare_digest(pkce_challenge_s256(verifier), challenge)


def _normalize_resource(resource: str, base_url: str) -> str:
    """Chuẩn hóa URL resource để so sánh audience: bỏ slash cuối,
    lowercase scheme + host."""
    try:
        parsed = urlparse((resource or "").strip())
    except Exception:
        return ""
    if not parsed.scheme or not parsed.hostname:
        return ""
    host = parsed.hostname.lower()
    port = f":{parsed.port}" if parsed.port else ""
    path = (parsed.path or "").rstrip("/")
    return f"{parsed.scheme.lower()}://{host}{port}{path}"


def www_authenticate_header(base_url: str, error: str = "invalid_token",
                           description: str = "",
                           resource_path: str = "/mcp") -> str:
    """Header WWW-Authenticate theo RFC 9728 §5.1: trỏ MCP client tới
    metadata của protected resource để tự discovery authorization server."""
    meta = base_url.rstrip("/") + "/.well-known/oauth-protected-resource" + ("/mcp" if resource_path == "/mcp" else "")
    value = (f'Bearer resource_metadata="{meta}", error="{error}", '
             'scope="read control files admin offline_access"')
    if description:
        safe = re.sub(r'["\r\n]', "", description)[:120]
        value += f', error_description="{safe}"'
    return value


async def parse_form(request) -> dict:
    """Đọc body application/x-www-form-urlencoded thành dict (không dùng
    request.form() để khỏi phụ thuộc python-multipart)."""
    try:
        body = await request.body()
    except Exception:
        return {}
    try:
        text = body.decode("utf-8")
    except Exception:
        return {}
    parsed = parse_qs(text, keep_blank_values=True)
    return {key: values[0] for key, values in parsed.items() if values}


def _public_client(rec):
    """Bản ghi client công khai (không bao giờ lộ secret hash)."""
    return {
        "id": rec.get("id"),
        "client_id": rec.get("client_id"),
        "name": rec.get("name", ""),
        "token_endpoint_auth_method": rec.get("token_endpoint_auth_method", "none"),
        "machines": list(rec.get("machines") or []),
        "tool_groups": list(rec.get("tool_groups") or []),
        "redirect_uris": list(rec.get("redirect_uris") or []),
        "dynamic": bool(rec.get("dynamic", False)),
        "enabled": bool(rec.get("enabled", True)),
        "created_at": int(rec.get("created_at", 0)),
        "last_used_at": int(rec.get("last_used_at", 0)),
    }


class OAuthStore:
    """Kho OAuth: client, authorization code, access/refresh token.

    Lưu trong oauth.json (riêng với auth.json để không phình file cũ).
    Secret client lưu scrypt (như mật khẩu admin); code/token chỉ lưu
    SHA-256 của giá trị thô — giá trị thô chỉ xuất hiện đúng 1 lần lúc
    tạo (secret) hoặc lúc cấp (code/token) rồi đưa cho người giữ."""

    def __init__(self, store):
        self.store = store

    # ----- Cài đặt -----
    def get_public_base_url(self) -> str:
        url = str(self.store.data.get("settings", {}).get(
            "public_base_url", DEFAULT_PUBLIC_BASE_URL) or "")
        return url.strip().rstrip("/") or DEFAULT_PUBLIC_BASE_URL

    def set_public_base_url(self, url: str):
        """Đặt URL công khai của server (dùng cho metadata + kiểm tra
        audience). Chỉ nhận https://host[:port], không path/fragment."""
        url = (url or "").strip().rstrip("/")
        parsed = urlparse(url)
        if (parsed.scheme != "https" or not parsed.hostname
                or parsed.path not in ("", "/") or parsed.fragment
                or parsed.query):
            raise ValueError(
                "public_base_url phai la https://host[:port], khong path/query/fragment")
        self.store.data.setdefault("settings", {})["public_base_url"] = url
        self.store.save()
        return url

    def mcp_url(self) -> str:
        return self.get_public_base_url() + "/mcp"

    # ----- OAuth client -----
    def _clients(self):
        return self.store.data.setdefault("clients", [])

    def _new_client_id(self) -> str:
        return "mango_oauth_" + new_token(16)

    def create_client(self, name, machines, tool_groups, redirect_uris,
                      auth_method: str = "client_secret_post"):
        """Tạo OAuth client đăng ký tay (confidential): admin đặt sẵn máy
        + nhóm tool + redirect URI. Trả (bản ghi công khai, secret thô
        chỉ hiện 1 lần này)."""
        if auth_method not in ("client_secret_post", "client_secret_basic"):
            raise ValueError("token_endpoint_auth_method khong ho tro")
        groups = normalize_scopes(tool_groups)
        if not groups:
            groups = ["read"]
        machines = [str(m) for m in (machines or [])]
        ok, msg = validate_redirect_uris(list(redirect_uris or []))
        if not ok:
            raise ValueError(msg)
        secret = new_token(32)
        rec = {
            "id": "oa_" + new_token(6).replace("-", "").replace("_", "")[:12],
            "client_id": self._new_client_id(),
            "name": (name or "oauth-client").strip() or "oauth-client",
            "secret_scrypt": hash_password(secret),
            "token_endpoint_auth_method": auth_method,
            "machines": machines,
            "tool_groups": groups,
            "redirect_uris": list(redirect_uris or []),
            "dynamic": False,
            "enabled": True,
            "created_at": _now(),
            "last_used_at": 0,
        }
        self._clients().append(rec)
        self.store.save()
        return _public_client(rec), secret

    def create_dynamic_client(self, name, redirect_uris, grant_types=None,
                              auth_method: str = "none"):
        """Đăng ký client động (RFC 7591): Gemini tự đăng ký khi add MCP.
        Client public (không secret, xác thực bằng PKCE). Chưa gắn máy
        nào — admin chọn máy + nhóm tool lúc xác nhận (consent)."""
        if auth_method != "none":
            raise ValueError(
                "Dang ky dong chi ho tro public client (token_endpoint_auth_method=none)")
        grants = grant_types or ["authorization_code", "refresh_token"]
        allowed_grants = {"authorization_code", "refresh_token"}
        if not set(grants) <= allowed_grants:
            raise ValueError("grant_types khong ho tro")
        ok, msg = validate_redirect_uris(list(redirect_uris or []))
        if not ok:
            raise ValueError(msg)
        dynamic = [c for c in self._clients() if c.get("dynamic")]
        if len(dynamic) >= MAX_DYNAMIC_CLIENTS:
            raise ValueError("Da qua nhieu client dang ky dong")
        rec = {
            "id": "oa_" + new_token(6).replace("-", "").replace("_", "")[:12],
            "client_id": self._new_client_id(),
            "name": (name or "dynamic-client").strip() or "dynamic-client",
            "secret_scrypt": None,
            "token_endpoint_auth_method": "none",
            "machines": [],
            "tool_groups": [],
            "redirect_uris": list(redirect_uris or []),
            "dynamic": True,
            "enabled": True,
            "created_at": _now(),
            "last_used_at": 0,
        }
        self._clients().append(rec)
        self.store.save()
        return _public_client(rec)

    def get_client(self, client_id: str):
        for rec in self._clients():
            if rec.get("client_id") == client_id:
                return rec
        return None

    def list_clients(self):
        return [_public_client(rec) for rec in self._clients()]

    def update_client(self, client_id: str, name=None, machines=None,
                      tool_groups=None, redirect_uris=None):
        """Sua ten/may/nhom tool/redirect URI cua OAuth client (1.3.1).
        Giu nguyen secret, enabled, created_at, last_used_at, dynamic.
        Dong thoi cap nhat snapshot quyen trong code/access/refresh
        token dang song cua client nay (machines, tool_groups, scope)
        de quyen moi co hieu luc ngay, khong can Gemini dang ky lai:
        admin sua tren dashboard chinh la xac nhan quyen moi.
        Tra (ban ghi cong khai, so token/code da cap nhat), None neu
        khong ton tai, ValueError neu gia tri khong hop le."""
        rec = self.get_client(client_id)
        if rec is None:
            return None
        # Kiem tra toan bo truoc khi ghi bat ky thu gi.
        new_name = rec.get("name")
        if name is not None:
            new_name = str(name).strip()
            if not new_name:
                raise ValueError("Ten client khong duoc de trong")
        new_machines = list(rec.get("machines") or [])
        if machines is not None:
            if not isinstance(machines, (list, tuple)):
                raise ValueError("machines phai la danh sach")
            new_machines = []
            for m in machines:
                m = str(m).strip()
                if m and m not in new_machines:
                    new_machines.append(m)
            if not new_machines:
                raise ValueError("Phai chon it nhat 1 may (hoac *)")
            if "*" in new_machines:
                new_machines = ["*"]
        new_groups = list(rec.get("tool_groups") or [])
        if tool_groups is not None:
            raw = tool_groups
            if isinstance(raw, str):
                raw = raw.replace(",", " ").split()
            if not isinstance(raw, (list, tuple)):
                raise ValueError("tool_groups phai la danh sach")
            for g in raw:
                g = str(g).strip().lower()
                if g.startswith("mcp:"):
                    g = g[4:]
                if g not in TOOL_GROUP_SCOPES:
                    raise ValueError("Nhom tool khong hop le: " + g)
            new_groups = normalize_scopes(list(raw))
            if not new_groups:
                raise ValueError("Phai chon it nhat 1 nhom tool")
        new_redirects = list(rec.get("redirect_uris") or [])
        if redirect_uris is not None:
            if not isinstance(redirect_uris, (list, tuple)):
                raise ValueError("redirect_uris phai la danh sach")
            new_redirects = [str(u).strip() for u in redirect_uris
                             if str(u).strip()]
            ok, msg = validate_redirect_uris(new_redirects)
            if not ok:
                raise ValueError(msg)
        rec["name"] = new_name
        rec["machines"] = new_machines
        rec["tool_groups"] = new_groups
        rec["redirect_uris"] = new_redirects
        updated = 0
        if machines is not None or tool_groups is not None:
            for key in ("codes", "access_tokens", "refresh_tokens"):
                for tok in self.store.data.get(key, []):
                    if tok.get("client_id") != client_id:
                        continue
                    tok["machines"] = list(new_machines)
                    tok["tool_groups"] = list(new_groups)
                    tok["scope"] = list(new_groups)
                    updated += 1
        self.store.save()
        return _public_client(rec), updated

    def set_client_enabled(self, client_id: str, enabled: bool) -> bool:
        rec = self.get_client(client_id)
        if rec is None:
            return False
        rec["enabled"] = bool(enabled)
        self.store.save()
        return True

    def delete_client(self, client_id: str) -> bool:
        before = len(self._clients())
        self.store.data["clients"] = [
            rec for rec in self._clients()
            if rec.get("client_id") != client_id]
        if len(self._clients()) == before:
            return False
        # Thu hồi toàn bộ code/token của client này.
        self.store.data["codes"] = [
            rec for rec in self.store.data.get("codes", [])
            if rec.get("client_id") != client_id]
        self.store.data["access_tokens"] = [
            rec for rec in self.store.data.get("access_tokens", [])
            if rec.get("client_id") != client_id]
        self.store.data["refresh_tokens"] = [
            rec for rec in self.store.data.get("refresh_tokens", [])
            if rec.get("client_id") != client_id]
        self.store.save()
        return True

    def rotate_client_secret(self, client_id: str):
        """Xoay secret của client confidential. Trả secret thô mới (chỉ
        hiện 1 lần) hoặc None nếu client public / không tồn tại."""
        rec = self.get_client(client_id)
        if rec is None or rec.get("token_endpoint_auth_method") == "none":
            return None
        secret = new_token(32)
        rec["secret_scrypt"] = hash_password(secret)
        self.store.save()
        return secret

    def verify_client_secret(self, client_id: str, secret: str):
        """Kiểm tra client authentication cho token/revoke endpoint.
        Trả bản ghi client nếu hợp lệ, ngược lại None.
        - Client public ("none"): chỉ hợp lệ khi KHÔNG đưa secret.
        - Client confidential: secret phải khớp scrypt đã lưu."""
        rec = self.get_client(client_id)
        if rec is None or not rec.get("enabled", True):
            return None
        method = rec.get("token_endpoint_auth_method", "none")
        if method == "none":
            return rec if not secret else None
        if not secret:
            return None
        stored = str(rec.get("secret_scrypt") or "")
        ok, _ = verify_password(secret, stored)
        return rec if ok else None

    def _touch_client(self, rec):
        now = _now()
        if now - int(rec.get("last_used_at", 0)) > 60:
            rec["last_used_at"] = now
            self.store.save()

    # ----- Authorization code -----
    def create_code(self, client_id, redirect_uri, code_challenge, scope,
                    resource, machines, tool_groups) -> str:
        code = new_token(24)
        rec = {
            "code_sha256": sha256(code),
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "scope": normalize_oauth_scopes(scope),
            "resource": resource or "",
            "machines": list(machines or []),
            "tool_groups": normalize_scopes(tool_groups) or ["read"],
            "created_at": _now(),
            "expires_at": _now() + AUTH_CODE_TTL_SECONDS,
            "used": False,
        }
        self.store.data.setdefault("codes", []).append(rec)
        self._prune()
        self.store.save()
        return code

    def consume_code(self, code, client_id, redirect_uri, code_verifier):
        """Đổi code lấy token: kiểm tra hash, đúng client, đúng redirect,
        chưa hết hạn, chưa dùng, PKCE S256 khớp. Code chỉ dùng 1 lần —
        đánh dấu đã dùng ngay cả khi PKCE sai (chống đoán verifier)."""
        if not code:
            return None
        digest = sha256(code)
        for rec in self.store.data.get("codes", []):
            if rec.get("code_sha256") != digest:
                continue
            if rec.get("used"):
                return None
            rec["used"] = True
            self.store.save()
            if rec.get("client_id") != client_id:
                return None
            if rec.get("redirect_uri") != redirect_uri:
                return None
            if _now() > int(rec.get("expires_at", 0)):
                return None
            if not valid_pkce_pair(code_verifier or "",
                                   rec.get("code_challenge", "")):
                return None
            return rec
        return None

    # ----- Access / refresh token -----
    def create_token_pair(self, client_id, scope, machines, tool_groups,
                          resource):
        """Cấp cặp access + refresh token mới. Trả (access thô, refresh
        thô, expires_in giây)."""
        now = _now()
        access = "mango_at_" + new_token(32)
        refresh = "mango_rt_" + new_token(32)
        scope = normalize_oauth_scopes(scope) or ["read"]
        groups = normalize_scopes(tool_groups) or ["read"]
        self.store.data.setdefault("access_tokens", []).append({
            "token_sha256": sha256(access),
            "client_id": client_id,
            "scope": scope,
            "machines": list(machines or []),
            "tool_groups": groups,
            "resource": resource or "",
            "created_at": now,
            "expires_at": now + ACCESS_TOKEN_TTL_SECONDS,
            "last_used_at": 0,
        })
        self.store.data.setdefault("refresh_tokens", []).append({
            "token_sha256": sha256(refresh),
            "client_id": client_id,
            "scope": scope,
            "machines": list(machines or []),
            "tool_groups": groups,
            "resource": resource or "",
            "created_at": now,
            "expires_at": now + REFRESH_TOKEN_TTL_SECONDS,
            "revoked": False,
            "replaced_by": "",
        })
        self._prune()
        self.store.save()
        return access, refresh, ACCESS_TOKEN_TTL_SECONDS

    def verify_access_token(self, token):
        """Kiểm tra OAuth access token cho MCP endpoint. Trả
        (bản ghi token, bản ghi client) nếu hợp lệ + client còn bật,
        ngược lại None."""
        if not token:
            return None
        digest = sha256(token)
        for rec in self.store.data.get("access_tokens", []):
            if rec.get("token_sha256") != digest:
                continue
            if _now() > int(rec.get("expires_at", 0)):
                return None
            client = self.get_client(rec.get("client_id", ""))
            if client is None or not client.get("enabled", True):
                return None
            self._touch_client(client)
            now = _now()
            if now - int(rec.get("last_used_at", 0)) > 60:
                rec["last_used_at"] = now
                self.store.save()
            return rec, client
        return None

    def refresh_tokens(self, refresh_token, client_id, scope=None):
        """Đổi refresh token lấy cặp token mới (xoay refresh token: token
        cũ vô hiệu ngay). Trả (access, refresh, expires_in, scope)
        hoặc None."""
        if not refresh_token:
            return None
        digest = sha256(refresh_token)
        for rec in self.store.data.get("refresh_tokens", []):
            if rec.get("token_sha256") != digest:
                continue
            if rec.get("revoked"):
                return None
            if rec.get("client_id") != client_id:
                return None
            if _now() > int(rec.get("expires_at", 0)):
                return None
            # Xoay: vô hiệu refresh token cũ rồi cấp cặp mới.
            rec["revoked"] = True
            rec["replaced_by"] = "rotated"
            new_scope = normalize_oauth_scopes(scope) if scope else list(rec.get("scope") or [])
            if scope and not new_scope:
                return None
            if scope:
                allowed = set(rec.get("scope") or [])
                if not set(new_scope) <= allowed:
                    return None
            self.store.save()
            granted = new_scope or list(rec.get("scope") or [])
            access, refresh, expires_in = self.create_token_pair(
                client_id, granted,
                rec.get("machines"), rec.get("tool_groups"),
                rec.get("resource"))
            return access, refresh, expires_in, granted
        return None

    def revoke_token(self, token: str) -> bool:
        """Thu hồi 1 access hoặc refresh token (RFC 7009). Trả True nếu
        tìm thấy token (dù đã hết hạn hay chưa)."""
        if not token:
            return False
        digest = sha256(token)
        found = False
        for rec in self.store.data.get("access_tokens", []):
            if rec.get("token_sha256") == digest:
                rec["expires_at"] = 0
                found = True
        for rec in self.store.data.get("refresh_tokens", []):
            if rec.get("token_sha256") == digest:
                rec["revoked"] = True
                found = True
        if found:
            self.store.save()
        return found

    def _prune(self):
        """Dọn code/token đã hết hạn để file oauth.json không phình to.
        Chỉ chạy lúc ghi mới (rẻ vì danh sách nhỏ)."""
        now = _now()
        self.store.data["codes"] = [
            rec for rec in self.store.data.get("codes", [])
            if not rec.get("used") and now <= int(rec.get("expires_at", 0))]
        self.store.data["access_tokens"] = [
            rec for rec in self.store.data.get("access_tokens", [])
            if now <= int(rec.get("expires_at", 0))]
        self.store.data["refresh_tokens"] = [
            rec for rec in self.store.data.get("refresh_tokens", [])
            if not rec.get("revoked")
            and now <= int(rec.get("expires_at", 0))]


def oauth_token_record(client_rec, token_rec):
    """Bản ghi quyền dạng token Agent để Router MCP dùng chung: máy nào
    + nhóm tool nào. Dùng cho cả access token OAuth."""
    return {
        "id": "oauth:" + str(client_rec.get("client_id", "")),
        "name": str(client_rec.get("name") or "oauth"),
        "machines": list(token_rec.get("machines") or []),
        "tool_groups": list(token_rec.get("tool_groups") or []),
        "enabled": True,
    }


# =====================================================================
# HTTP handlers (đăng ký route trong app.py).
# =====================================================================
def _oauth_error(error: str, description: str, status_code: int = 400):
    return JSONResponse({"error": error, "error_description": description},
                        status_code=status_code)


async def protected_resource_metadata(request):
    """RFC 9728: metadata của MCP endpoint (protected resource). Phục vụ
    cả /.well-known/oauth-protected-resource và .../mcp (MCP spec yêu
    cầu client tự discovery authorization server từ đây)."""
    oauth = request.app.state.oauth
    base = oauth.get_public_base_url()
    # Claude so resource khớp đúng URL người dùng nhập: bản metadata
    # gốc phục vụ URL domain-only, bản /mcp phục vụ URL chuẩn /mcp.
    resource = oauth.mcp_url() if request.url.path.endswith("/mcp") else base
    return JSONResponse({
        "resource": resource,
        "authorization_servers": [base],
        "scopes_supported": list(OAUTH_SCOPES),
        "bearer_methods_supported": ["header"],
        "resource_documentation": base + "/dashboard",
    })


async def authorization_server_metadata(request):
    """RFC 8414: metadata của authorization server."""
    oauth = request.app.state.oauth
    base = oauth.get_public_base_url()
    return JSONResponse({
        "issuer": base,
        "authorization_endpoint": base + "/oauth/authorize",
        "token_endpoint": base + "/oauth/token",
        "registration_endpoint": base + "/oauth/register",
        "revocation_endpoint": base + "/oauth/revoke",
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "authorization_response_iss_parameter_supported": True,
        "service_documentation": base + "/dashboard",
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": [
            "client_secret_post", "client_secret_basic", "none"],
        "revocation_endpoint_auth_methods_supported": [
            "client_secret_post", "client_secret_basic", "none"],
        "scopes_supported": list(OAUTH_SCOPES),
    })


async def oauth_register(request):
    """Đăng ký client động (RFC 7591): Gemini tự đăng ký khi add MCP.
    Chỉ tạo public client (không secret, xác thực bằng PKCE). Giới hạn
    10 lần/giờ/IP để không ai đăng ký ồ ạt client giả."""
    from .security import real_client_ip
    st = request.app.state
    client_ip = real_client_ip(request)
    limiter = getattr(st, "oauth_register_limiter", None)
    if limiter is not None and not limiter.allow(client_ip):
        return _oauth_error("temporarily_unavailable",
                            "Qua nhieu lan dang ky, thu lai sau", 429)
    try:
        body = await request.json()
    except Exception:
        return _oauth_error("invalid_request", "Yeu cau phai la JSON", 400)
    if not isinstance(body, dict):
        return _oauth_error("invalid_request", "Yeu cau phai la JSON object", 400)
    redirect_uris = body.get("redirect_uris") or []
    if not isinstance(redirect_uris, list) or not redirect_uris:
        return _oauth_error("invalid_redirect_uri",
                            "Can it nhat 1 redirect_uri", 400)
    grant_types = body.get("grant_types") or ["authorization_code", "refresh_token"]
    response_types = body.get("response_types") or ["code"]
    if not isinstance(response_types, list) or \
            not set(str(x) for x in response_types) <= {"code"}:
        return _oauth_error("invalid_client_metadata",
                            "response_types chi ho tro code", 400)
    auth_method = str(body.get("token_endpoint_auth_method") or "none")
    try:
        rec = st.oauth.create_dynamic_client(
            str(body.get("client_name") or "mcp-client"),
            [str(u) for u in redirect_uris],
            grant_types=[str(g) for g in grant_types],
            auth_method=auth_method)
    except ValueError as exc:
        return _oauth_error("invalid_client_metadata", str(exc), 400)
    st.audit.append("oauth.register", actor="oauth:" + rec["client_id"],
                    ok=True)
    return JSONResponse({
        "client_id": rec["client_id"],
        "client_id_issued_at": rec["created_at"],
        "client_secret_expires_at": 0,
        "redirect_uris": rec["redirect_uris"],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "scope": scopes_to_str(body.get("scope") or OAUTH_SCOPES),
        "token_endpoint_auth_method": "none",
        "client_name": rec["name"],
    }, status_code=201)


def _authorize_error_page(message: str):
    return HTMLResponse(
        "<!DOCTYPE html><html lang=\"vi\"><head><meta charset=\"utf-8\">"
        "<title>Mango Server — OAuth</title></head><body style=\"font-family:"
        "system-ui,Arial,sans-serif;background:#0b1220;color:#e2e8f0;"
        "padding:24px\"><h1>Không thể xác thực OAuth</h1><p>" + message +
        "</p><p><a href=\"/dashboard\" style=\"color:#3b82f6\">Về dashboard</a>"
        "</p></body></html>", status_code=400)


def _authorize_csp(redirect_uri: str) -> str:
    """CSP cho trang authorize: form-action phai cho phep origin cua
    redirect_uri da duoc kiem tra, neu khong trinh duyet chan redirect
    sau khi submit form consent (CSP form-action 'self' chan ca chuoi
    redirect sang oauth-redirect.googleusercontent.com cua Gemini:
    bam Cho phep khong co tac dung gi du server da cap code)."""
    origin = ""
    try:
        parsed = urlparse(str(redirect_uri or ""))
        if parsed.scheme in ("http", "https") and parsed.netloc:
            origin = f"{parsed.scheme}://{parsed.netloc}"
    except Exception:
        origin = ""
    form_action = "form-action 'self'" + (f" {origin}" if origin else "")
    return ("default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; frame-ancestors 'none'; "
            f"base-uri 'self'; {form_action}")


def _authorize_response(request, client, params, scope, resource, state,
                        error: str = "", status_code: int = 200):
    return HTMLResponse(
        _authorize_html(request, client, params, scope, resource, state,
                        error=error),
        status_code=status_code,
        headers={"Content-Security-Policy":
                 _authorize_csp(str(params.get("redirect_uri", "")))})


def _redirect_url(redirect_uri, params):
    """Ghep query params vao redirect_uri, URL-encode dung chuan.

    state cua Gemini dai va co the chua ky tu dac biet; noi chuoi tho
    ("&state=" + state) lam hong query. Luon dung urlencode."""
    sep = "&" if "?" in redirect_uri else "?"
    return redirect_uri + sep + urlencode(params)


def _redirect_interstitial(url: str):
    """Trang trung gian chuyen huong sau khi submit form consent.

    Redirect 302 thang tu form POST bi trinh duyet chan lang le (CSP
    form-action, ke ca khi da cho phep origin dich - Gemini 2026-12-16:
    server cap code ok, trang dung im, khong toi duoc Google). Trang
    200 nay tu chuyen bang meta refresh + JS, kem link bam tay neu tu
    chuyen bi chan; dieu huong kieu nay khong qua form-action nua.
    URL chua code/state nen cam cache + referrer.
    """
    esc = lambda s: (str(s).replace("&", "&amp;").replace("<", "&lt;")
                     .replace(">", "&gt;").replace('"', "&quot;"))
    html = (
        "<!DOCTYPE html><html lang=\"vi\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, "
        "initial-scale=1\">"
        f"<meta http-equiv=\"refresh\" content=\"0;url={esc(url)}\">"
        "<title>Mango Server — OAuth</title></head>"
        "<body style=\"font-family:system-ui,Arial,sans-serif;"
        "background:#0b1220;color:#e2e8f0;padding:24px;max-width:640px;"
        "margin:0 auto\">"
        "<h1>Đang chuyển về ứng dụng…</h1>"
        "<p>Nếu trang không tự chuyển, hãy bấm vào liên kết dưới đây:</p>"
        f"<p><a href=\"{esc(url)}\" style=\"color:#3b82f6\">"
        "Tiếp tục về Gemini / ứng dụng đã yêu cầu</a></p>"
        f"<script>location.replace({json.dumps(url)});</script>"
        "</body></html>")
    return HTMLResponse(html, status_code=200, headers={
        "Content-Security-Policy": _authorize_csp(url),
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
    })


def _error_redirect(redirect_uri, code, desc, state="",
                    interstitial=False, issuer=""):
    """Redirect loi OAuth ve client, kem state (neu client co gui).

    RFC 6749 4.1.2.1: neu authorize request co state, error response
    PHAI tra lai dung state do. Thieu state, Gemini dung ngay voi loi
    'The parameter "state" must be set in the query string'.
    Loi tra sau form POST dung trang trung gian (interstitial) de
    khong bi CSP form-action chan nhu redirect thanh cong.
    """
    params = {"error": code, "error_description": desc}
    if issuer:
        params["iss"] = issuer
    if state:
        params["state"] = state
    url = _redirect_url(redirect_uri, params)
    if interstitial:
        return _redirect_interstitial(url)
    return RedirectResponse(url, status_code=302)


def _check_authorize_params(request, params):
    """Kiểm tra tham số authorize request. Trả ((client, scope, resource,
    state), None) nếu hợp lệ; ngược lại (None, error) trong đó error là
    trang lỗi 400 (redirect URI sai — không redirect để tránh open
    redirector) hoặc tuple (redirect_uri, error_code, description) để
    redirect lỗi về client."""
    oauth = request.app.state.oauth
    client_id = str(params.get("client_id", ""))
    redirect_uri = str(params.get("redirect_uri", ""))
    client = oauth.get_client(client_id) if client_id else None
    if client is None or not client.get("enabled", True):
        return None, _authorize_error_page(
            "OAuth client khong ton tai hoac da bi tat.")
    if not is_allowed_redirect_uri(redirect_uri, client.get("redirect_uris")):
        return None, _authorize_error_page(
            "redirect_uri khong hop le hoac chua dang ky cho client nay.")
    if params.get("response_type") != "code":
        return None, (redirect_uri, "unsupported_response_type",
                      "Chi ho tro response_type=code")
    challenge = str(params.get("code_challenge", ""))
    method = str(params.get("code_challenge_method", ""))
    if method != "S256" or not 43 <= len(challenge) <= 128:
        return None, (redirect_uri, "invalid_request",
                      "Bat buoc PKCE S256 (code_challenge_method=S256)")
    scope = normalize_oauth_scopes(params.get("scope", ""))
    if params.get("scope") and not scope:
        return None, (redirect_uri, "invalid_scope",
                      "Scope khong hop le (chi nhan read, control, files, admin, offline_access)")
    resource = str(params.get("resource", "") or "")
    if resource:
        allowed = {
            _normalize_resource(oauth.mcp_url(), oauth.get_public_base_url()),
            _normalize_resource(oauth.get_public_base_url(),
                                oauth.get_public_base_url()),
        }
        got = _normalize_resource(resource, oauth.get_public_base_url())
        if not got or got not in allowed:
            return None, (redirect_uri, "invalid_target",
                          "resource phai la URL MCP cua server nay")
    state = str(params.get("state", "") or "")
    if len(state) > MAX_STATE_LENGTH:
        return None, (redirect_uri, "invalid_request", "state qua dai")
    return (client, scope, resource, state), None


def _authorize_html(request, client, params, scope, resource, state,
                    error: str = ""):
    """Trang đăng nhập / xác nhận quyền. Chưa có session dashboard thì
    hiện form đăng nhập admin trước; có session rồi thì hiện form consent
    (chọn máy + nhóm tool). Mọi tham số OAuth được giữ trong hidden field."""
    from .dashboard import _session_id
    sessions = request.app.state.sessions
    logged_in = sessions.valid(_session_id(request))
    registry = request.app.state.registry
    machines = [m for m in registry.list_public()
                if m.get("status") == "approved"]
    fixed_machines = list(client.get("machines") or [])
    fixed_groups = list(client.get("tool_groups") or [])
    esc = lambda s: (str(s).replace("&", "&amp;").replace("<", "&lt;")
                     .replace(">", "&gt;").replace('"', "&quot;"))
    hidden = "".join(
        f"<input type=\"hidden\" name=\"{k}\" value=\"{esc(v)}\">"
        for k, v in params.items() if k not in ("action",))
    csrf = sessions.csrf_token(_session_id(request)) if logged_in else ""
    style = ("font-family:system-ui,Arial,sans-serif;background:#0b1220;"
             "color:#e2e8f0;padding:24px;max-width:640px;margin:0 auto")
    head = ("<!DOCTYPE html><html lang=\"vi\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<title>Mango Server — OAuth</title></head>"
            f"<body style=\"{style}\">")
    if error:
        head += f"<p style=\"color:#fca5a5\">{esc(error)}</p>"
    redirect_host = urlparse(str(params.get("redirect_uri", ""))).hostname or ""
    head += (f"<h1>Cho phép ứng dụng truy cập Mango Server?</h1>"
             f"<p>Ứng dụng <b>{esc(client.get('name') or '')}</b> "
             f"(client_id <code>{esc(client.get('client_id') or '')}</code>) "
             "muốn truy cập các máy của bạn qua MCP.</p>"
             f"<p>Sau khi xác nhận sẽ chuyển về <b>{esc(redirect_host)}</b>.</p>")
    if not logged_in:
        return head + (
            "<h2>Đăng nhập quản trị</h2>"
            "<form method=\"post\" action=\"/oauth/authorize\">" + hidden +
            "<input type=\"hidden\" name=\"action\" value=\"login\">"
            "<p><input type=\"password\" name=\"password\" placeholder=\"Mật khẩu quản trị\" "
            "style=\"padding:8px;width:100%\" autofocus></p>"
            "<p><button type=\"submit\" style=\"padding:8px 16px\">Đăng nhập</button></p>"
            "</form></body></html>")
    if fixed_machines:
        machine_html = ("<p>Máy được phép: <b>" +
                        ", ".join(esc(m) for m in fixed_machines) + "</b></p>")
    else:
        machine_html = "<p>Chọn máy cho phép truy cập:</p>" + "".join(
            f"<label style=\"display:block\"><input type=\"checkbox\" "
            f"name=\"machines\" value=\"{esc(m['machine_id'])}\"> "
            f"{esc(m.get('name') or m['machine_id'])} "
            f"({esc(m['machine_id'])})</label>" for m in machines)
        if not machines:
            machine_html += ("<p style=\"color:#fca5a5\">Chưa có máy nào "
                             "được duyệt — hãy duyệt máy trên dashboard trước.</p>")
    if fixed_groups:
        group_html = ("<p>Nhóm tool: <b>" +
                      ", ".join(esc(g) for g in fixed_groups) + "</b></p>")
    else:
        group_html = "<p>Chọn nhóm tool cho phép:</p>" + "".join(
            f"<label style=\"display:block\"><input type=\"checkbox\" "
            f"name=\"tool_groups\" value=\"{g}\""
            + (" checked" if g in (scope or ["read"]) else "") +
            f"> {g}</label>" for g in TOOL_GROUP_SCOPES)
    scope_text = ", ".join(scope) if scope else "mặc định của client"
    return head + (
        f"<p>Scope yêu cầu: <b>{esc(scope_text)}</b></p>"
        "<form method=\"post\" action=\"/oauth/authorize\">" +
        machine_html + group_html + hidden +
        "<input type=\"hidden\" name=\"action\" value=\"consent\">"
        f"<input type=\"hidden\" name=\"csrf\" value=\"{esc(csrf)}\">"
        "<p><button type=\"submit\" style=\"padding:8px 16px\">Cho phép</button> "
        "<button type=\"submit\" name=\"deny\" value=\"1\" "
        "style=\"padding:8px 16px\">Từ chối</button></p>"
        "</form></body></html>")


async def oauth_authorize_get(request):
    """GET /oauth/authorize: hiện trang đăng nhập / xác nhận quyền."""
    params = dict(request.query_params)
    checked, err = _check_authorize_params(request, params)
    if err is not None:
        if isinstance(err, tuple):
            redirect_uri, code, desc = err
            request.app.state.audit.append(
                "oauth.authorize_rejected", ok=False, error=code,
                client_id=str(params.get("client_id", ""))[:80],
                redirect_host=urlparse(redirect_uri).hostname or "")
            return _error_redirect(
                redirect_uri, code, desc,
                state=str(params.get("state", "") or ""),
                issuer=request.app.state.oauth.get_public_base_url())
        request.app.state.audit.append(
            "oauth.authorize_rejected", ok=False,
            error="invalid_client_or_redirect",
            client_id=str(params.get("client_id", ""))[:80],
            redirect_host=urlparse(str(params.get("redirect_uri", ""))).hostname or "")
        return err
    client, scope, resource, state = checked
    return _authorize_response(request, client, params, scope, resource,
                               state)


async def oauth_authorize_post(request):
    """POST /oauth/authorize: action=login (đăng nhập admin) hoặc
    action=consent (cấp authorization code rồi redirect về redirect_uri)."""
    from .dashboard import _session_id
    from .security import real_client_ip
    st = request.app.state
    form = await parse_form(request)
    # Giữ lại body thô để đọc checkbox gửi nhiều giá trị cùng tên.
    try:
        raw_body = (await request.body()).decode("utf-8")
    except Exception:
        raw_body = ""
    action = str(form.get("action", ""))
    params = {k: v for k, v in form.items()
              if k not in ("action", "password", "csrf", "machines",
                           "tool_groups", "deny")}
    checked, err = _check_authorize_params(request, params)
    if err is not None:
        if isinstance(err, tuple):
            redirect_uri, code, desc = err
            st.audit.append(
                "oauth.authorize_rejected", ok=False, error=code,
                client_id=str(params.get("client_id", ""))[:80],
                redirect_host=urlparse(redirect_uri).hostname or "")
            return _error_redirect(
                redirect_uri, code, desc,
                state=str(params.get("state", "") or ""),
                interstitial=True,
                issuer=st.oauth.get_public_base_url())
        st.audit.append(
            "oauth.authorize_rejected", ok=False,
            error="invalid_client_or_redirect",
            client_id=str(params.get("client_id", ""))[:80],
            redirect_host=urlparse(str(params.get("redirect_uri", ""))).hostname or "")
        return err
    client, scope, resource, state = checked
    redirect_uri = str(params.get("redirect_uri", ""))

    def _redirect_error(code, desc):
        return _error_redirect(redirect_uri, code, desc, state=state,
                               interstitial=True,
                               issuer=st.oauth.get_public_base_url())

    if action == "login":
        limiter = getattr(st, "login_limiter", None)
        client_ip = real_client_ip(request)
        if limiter is not None and limiter.is_blocked(client_ip):
            return _authorize_response(request, client, params, scope, resource, state, error="Qua nhieu lan dang nhap sai, thu lai sau 15 phut.",
                status_code=429)
        password = str(form.get("password", ""))
        if not st.auth.verify_admin_password(password):
            if limiter is not None:
                limiter.record_failure(client_ip)
            return _authorize_response(request, client, params, scope, resource, state, error="Mật khẩu không đúng.", status_code=401)
        if limiter is not None:
            limiter.record_success(client_ip)
        sid = st.sessions.rotate(_session_id(request))
        csrf = st.sessions.csrf_token(sid)
        secure_cookie = request.url.scheme == "https"
        # Đăng nhập xong: redirect về lại GET /oauth/authorize với cùng
        # tham số (PRG) để trình duyệt gửi kèm cookie session mới và
        # hiện form consent — không render consent ngay vì request hiện
        # tại chưa có cookie session.
        from urllib.parse import urlencode
        query = urlencode({k: v for k, v in params.items()})
        resp = RedirectResponse("/oauth/authorize?" + query, status_code=302)
        resp.set_cookie("ms_session", sid, httponly=True, samesite="lax",
                        path="/", max_age=12 * 3600, secure=secure_cookie)
        resp.set_cookie("ms_csrf", csrf, samesite="lax", path="/",
                        max_age=12 * 3600, secure=secure_cookie)
        st.audit.append("oauth.login", actor="admin", ok=True)
        return resp

    if action != "consent":
        return _redirect_error("invalid_request", "Thieu action")
    sessions = st.sessions
    sid = _session_id(request)
    if not sessions.valid(sid):
        return _authorize_response(request, client, params, scope, resource, state, error="Phiên đã hết hạn, hãy đăng nhập lại.", status_code=401)
    if not sessions.valid_csrf(sid, str(form.get("csrf", ""))):
        return _authorize_response(request, client, params, scope, resource, state, error="CSRF token không hợp lệ, hãy tải lại trang.",
            status_code=403)
    if str(form.get("deny", "")) == "1":
        return _redirect_error("access_denied", "Nguoi dung tu choi")
    # Máy + nhóm tool được cấp: client đăng ký tay dùng binding cố định;
    # client đăng ký động dùng lựa chọn của admin trên form consent.
    fixed_machines = list(client.get("machines") or [])
    fixed_groups = list(client.get("tool_groups") or [])
    if fixed_machines:
        machines = fixed_machines
    else:
        multi = parse_qs(raw_body, keep_blank_values=True)
        machines = multi.get("machines", [])
        approved = {m["machine_id"] for m in st.registry.list_public()
                    if m.get("status") == "approved"}
        machines = [m for m in machines if m in approved]
        if not machines:
            return _authorize_response(request, client, params, scope, resource, state, error="Hãy chọn ít nhất 1 máy đã được duyệt.",
                status_code=400)
    if fixed_groups:
        groups = fixed_groups
    else:
        multi = parse_qs(raw_body, keep_blank_values=True)
        groups = normalize_scopes(multi.get("tool_groups", []))
        if not groups:
            groups = ["read"]
    granted_scope = [g for g in (scope or groups) if g in groups]
    if "offline_access" in scope:
        granted_scope.append("offline_access")
    if not granted_scope:
        return _redirect_error("invalid_scope",
                               "Scope yeu cau khong nam trong quyen duoc cap")
    code = st.oauth.create_code(
        client["client_id"], redirect_uri,
        str(params.get("code_challenge", "")), granted_scope, resource,
        machines, groups)
    st.audit.append("oauth.authorize", actor="oauth:" + client["client_id"],
                    machines=machines, scope=granted_scope, ok=True)
    success_params = {"code": code,
                      "iss": st.oauth.get_public_base_url()}
    if state:
        success_params["state"] = state
    return _redirect_interstitial(
        _redirect_url(redirect_uri, success_params))


async def oauth_token(request):
    """POST /oauth/token: đổi code lấy token (authorization_code) hoặc
    xoay refresh token (refresh_token). Client xác thực bằng
    client_secret_post (body), client_secret_basic (header) hoặc không
    cần secret với public client (DCR)."""
    from .security import real_client_ip
    st = request.app.state
    form = await parse_form(request)
    client_ip = real_client_ip(request)
    limiter = getattr(st, "oauth_token_limiter", None)
    if limiter is not None and limiter.is_blocked(client_ip):
        return _oauth_error("temporarily_unavailable",
                            "Qua nhieu lan xac thuc sai, thu lai sau", 429)

    def _fail(error, desc, status=400):
        if limiter is not None:
            limiter.record_failure(client_ip)
        return _oauth_error(error, desc, status)

    # --- Client authentication ---
    client_id = str(form.get("client_id", "") or "")
    client_secret = str(form.get("client_secret", "") or "")
    basic = request.headers.get("authorization", "")
    if basic.lower().startswith("basic "):
        try:
            decoded = base64.b64decode(basic[6:].strip()).decode("utf-8")
            basic_id, _, basic_secret = decoded.partition(":")
            if basic_id:
                client_id = basic_id
                client_secret = basic_secret
        except Exception:
            return _fail("invalid_client", "Authorization Basic khong hop le", 401)
    client = st.oauth.verify_client_secret(client_id, client_secret) \
        if client_id else None
    if client is None:
        return _fail("invalid_client",
                     "client_id hoac client_secret khong dung", 401)
    if limiter is not None:
        limiter.record_success(client_ip)

    grant_type = str(form.get("grant_type", "") or "")
    resource = str(form.get("resource", "") or "")
    if resource:
        allowed = {
            _normalize_resource(st.oauth.mcp_url(),
                                st.oauth.get_public_base_url()),
            _normalize_resource(st.oauth.get_public_base_url(),
                                st.oauth.get_public_base_url()),
        }
        got = _normalize_resource(resource, st.oauth.get_public_base_url())
        if not got or got not in allowed:
            return _fail("invalid_target", "resource phai la URL MCP cua server nay")

    if grant_type == "authorization_code":
        code = str(form.get("code", "") or "")
        redirect_uri = str(form.get("redirect_uri", "") or "")
        verifier = str(form.get("code_verifier", "") or "")
        if not code or not redirect_uri or not verifier:
            return _fail("invalid_request", "Thieu code, redirect_uri hoac code_verifier")
        rec = st.oauth.consume_code(code, client["client_id"], redirect_uri, verifier)
        if rec is None:
            return _fail("invalid_grant", "code khong hop le, het han, da dung hoac PKCE sai")
        if resource and rec.get("resource") and \
                _normalize_resource(resource, st.oauth.get_public_base_url()) != \
                _normalize_resource(rec.get("resource"),
                                    st.oauth.get_public_base_url()):
            return _fail("invalid_target", "resource khong khop voi luc authorize")
        access, refresh, expires_in = st.oauth.create_token_pair(
            client["client_id"], rec.get("scope"), rec.get("machines"),
            rec.get("tool_groups"), rec.get("resource") or st.oauth.mcp_url())
        st.audit.append("oauth.token", actor="oauth:" + client["client_id"],
                        grant="authorization_code", ok=True)
        return JSONResponse({
            "access_token": access, "token_type": "Bearer",
            "expires_in": expires_in, "refresh_token": refresh,
            "scope": scopes_to_str(rec.get("scope")),
        })
    if grant_type == "refresh_token":
        refresh_token = str(form.get("refresh_token", "") or "")
        if not refresh_token:
            return _fail("invalid_request", "Thieu refresh_token")
        scope = normalize_oauth_scopes(form.get("scope", "")) \
            if form.get("scope") else None
        pair = st.oauth.refresh_tokens(refresh_token, client["client_id"], scope)
        if pair is None:
            return _fail("invalid_grant",
                         "refresh_token khong hop le, het han hoac da bi xoay")
        access, refresh, expires_in, granted_scope = pair
        st.audit.append("oauth.token", actor="oauth:" + client["client_id"],
                        grant="refresh_token", ok=True)
        return JSONResponse({
            "access_token": access, "token_type": "Bearer",
            "expires_in": expires_in, "refresh_token": refresh,
            "scope": scopes_to_str(granted_scope),
        })
    return _fail("unsupported_grant_type",
                 "Chi ho tro authorization_code va refresh_token")


async def oauth_revoke(request):
    """POST /oauth/revoke (RFC 7009): thu hồi access hoặc refresh token.
    Luôn trả 200 (kể cả token không tồn tại) để không lộ thông tin."""
    st = request.app.state
    form = await parse_form(request)
    client_id = str(form.get("client_id", "") or "")
    client_secret = str(form.get("client_secret", "") or "")
    basic = request.headers.get("authorization", "")
    if basic.lower().startswith("basic "):
        try:
            decoded = base64.b64decode(basic[6:].strip()).decode("utf-8")
            basic_id, _, basic_secret = decoded.partition(":")
            if basic_id:
                client_id = basic_id
                client_secret = basic_secret
        except Exception:
            return JSONResponse({}, status_code=200)
    client = st.oauth.verify_client_secret(client_id, client_secret) \
        if client_id else None
    if client is None:
        return JSONResponse({}, status_code=200)
    token = str(form.get("token", "") or "")
    if token:
        st.oauth.revoke_token(token)
        st.audit.append("oauth.revoke", actor="oauth:" + client["client_id"],
                        ok=True)
    return JSONResponse({}, status_code=200)
