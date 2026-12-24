"""Test OAuth 2.0 cho Mango Server 1.3.0 (Gemini / MCP client chuẩn).

Chạy app thật trên thư mục data tạm (Starlette TestClient), không cần
mạng/tunnel hay tài khoản Gemini thật: mock OAuth client chạy đúng flow
chuẩn (đăng ký động RFC 7591, authorize code + PKCE S256, đổi code lấy
token, refresh xoay token, thu hồi).

- Metadata RFC 8414 + RFC 9728, 401 kèm WWW-Authenticate.
- Client đăng ký tay (dashboard) + client đăng ký động (Gemini).
- PKCE sai / code dùng 2 lần / token hết hạn / thu hồi client đều bị chặn.
- Bearer agent token cũ vẫn chạy trên /mcp.
"""
import base64
import hashlib
import html as html_lib
import re
import json
import os
import sys
import tempfile
import unittest
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))

from starlette.testclient import TestClient

from mangoserver.app import build_app
from mangoserver.oauth import pkce_challenge_s256

ADMIN_PASSWORD = "test-admin-password"
MCP_URL = "https://your-server.example.com/mcp"
VERTEX_REDIRECT = "https://vertexaisearch.cloud.google.com/oauth-redirect"
GOOGLE_REDIRECT = "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-abc123"


def _pkce():
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    return verifier, pkce_challenge_s256(verifier)


class OAuthTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.app = build_app(self.tmp)
        self.app.state.auth.set_admin_password(ADMIN_PASSWORD)
        _, self.legacy_token = self.app.state.auth.create_agent_token(
            "test-agent", ["*"], ["read", "control", "files", "admin"])
        # 1 máy test đã duyệt (để gắn scope OAuth vào).
        self.machine_id = "mango_test_oauth"
        self.app.state.registry.enroll("may-oauth-test", "0.15.0",
                                       "secret-may-test", self.machine_id)
        self.app.state.registry.set_status(self.machine_id, "approved")
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.csrf = self._login()

    def _login(self):
        r = self.client.post("/api/login", json={"password": ADMIN_PASSWORD})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["csrf_token"]

    def _headers(self):
        return {"X-CSRF-Token": self.csrf}

    def _create_oauth_client(self, name="gemini", machines=None,
                             groups=None, redirects=None):
        body = {
            "name": name,
            "machines": machines if machines is not None else [self.machine_id],
            "tool_groups": groups if groups is not None else ["read"],
            "redirect_uris": redirects if redirects is not None else [VERTEX_REDIRECT],
        }
        r = self.client.post("/api/oauth-clients", json=body,
                             headers=self._headers())
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def _authorize_url(self, client_id, redirect_uri=VERTEX_REDIRECT,
                       scope="read", state="state123", resource=MCP_URL):
        verifier, challenge = _pkce()
        params = {
            "client_id": client_id, "redirect_uri": redirect_uri,
            "response_type": "code", "code_challenge": challenge,
            "code_challenge_method": "S256", "scope": scope,
            "state": state, "resource": resource,
        }
        query = "&".join(f"{k}={v}" for k, v in params.items())
        return "/oauth/authorize?" + query, verifier, params

    def _consent(self, params, machines=None, groups=None):
        data = dict(params)
        data["action"] = "consent"
        data["csrf"] = self.csrf
        if machines is not None:
            data["machines"] = machines
        if groups is not None:
            data["tool_groups"] = groups
        return self.client.post("/oauth/authorize", data=data,
                                follow_redirects=False)

    def _redirect_target(self, r):
        """URL dich sau consent: trang trung gian 200 (meta refresh +
        link bam tay, tranh CSP form-action chan redirect 302 tu form)
        hoac 302 cu. Tra URL da giai ma HTML entity."""
        if r.status_code == 302:
            return r.headers["location"]
        self.assertEqual(r.status_code, 200, r.text)
        m = re.search(r'<a href="([^"]+)"', r.text)
        self.assertIsNotNone(m, r.text[:500])
        return html_lib.unescape(m.group(1))

    def _exchange_code(self, client_id, secret, code, verifier,
                       redirect_uri=VERTEX_REDIRECT, resource=MCP_URL,
                       use_basic=False):
        data = {
            "grant_type": "authorization_code", "code": code,
            "redirect_uri": redirect_uri, "code_verifier": verifier,
            "resource": resource,
        }
        headers = {}
        if use_basic:
            raw = base64.b64encode(f"{client_id}:{secret}".encode()).decode()
            headers["Authorization"] = "Basic " + raw
        else:
            data["client_id"] = client_id
            if secret:
                data["client_secret"] = secret
        return self.client.post("/oauth/token", data=data, headers=headers)

    def _full_flow(self, client_id, secret, machines=None, groups=None,
                   use_basic=False):
        """Chạy trọn flow authorize -> token. Trả (token_json, verifier)."""
        url, verifier, params = self._authorize_url(client_id)
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("Cho phép", r.text)
        r = self._consent(params, machines=machines, groups=groups)
        location = self._redirect_target(r)
        self.assertTrue(location.startswith(VERTEX_REDIRECT), location)
        code = parse_qs(urlparse(location).query)["code"][0]
        self.assertEqual(parse_qs(urlparse(location).query)["state"][0],
                         "state123")
        r = self._exchange_code(client_id, secret, code, verifier,
                                use_basic=use_basic)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json(), verifier

    def _mcp(self, token, method, params=None, req_id=1):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        body = {"jsonrpc": "2.0", "id": req_id, "method": method,
                "params": params or {}}
        return self.client.post("/mcp", json=body, headers=headers)

    # ----- Metadata + 401 -----
    def test_protected_resource_metadata(self):
        for path in ("/.well-known/oauth-protected-resource",
                     "/.well-known/oauth-protected-resource/mcp"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, r.text)
            body = r.json()
            expected = MCP_URL if path.endswith("/mcp") else \
                "https://your-server.example.com"
            self.assertEqual(body["resource"], expected)
            self.assertIn("https://your-server.example.com",
                          body["authorization_servers"])
            self.assertIn("read", body["scopes_supported"])

    def test_authorization_server_metadata(self):
        r = self.client.get("/.well-known/oauth-authorization-server")
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["issuer"], "https://your-server.example.com")
        self.assertTrue(body["authorization_endpoint"].endswith("/oauth/authorize"))
        self.assertTrue(body["token_endpoint"].endswith("/oauth/token"))
        self.assertTrue(body["registration_endpoint"].endswith("/oauth/register"))
        self.assertEqual(body["code_challenge_methods_supported"], ["S256"])
        self.assertIn("authorization_code", body["grant_types_supported"])
        self.assertIn("refresh_token", body["grant_types_supported"])
        self.assertIn("client_secret_post",
                      body["token_endpoint_auth_methods_supported"])
        self.assertIn("none", body["token_endpoint_auth_methods_supported"])

    def test_mcp_401_has_www_authenticate(self):
        r = self._mcp(None, "tools/list")
        self.assertEqual(r.status_code, 401)
        www = r.headers.get("www-authenticate", "")
        self.assertIn("resource_metadata=", www)
        self.assertIn(".well-known/oauth-protected-resource/mcp", www)
        r = self._mcp("sai-token", "tools/list")
        self.assertEqual(r.status_code, 401)
        self.assertIn("resource_metadata=",
                      r.headers.get("www-authenticate", ""))

    # ----- Đăng ký client -----
    def test_dashboard_create_oauth_client(self):
        created = self._create_oauth_client()
        self.assertTrue(created["client_id"].startswith("mango_oauth_"))
        self.assertTrue(created["client_secret"])
        # List không lộ secret.
        r = self.client.get("/api/oauth-clients")
        self.assertEqual(r.status_code, 200)
        clients = r.json()["clients"]
        self.assertEqual(len(clients), 1)
        # List không lộ secret: không có key client_secret / secret_scrypt
        # (chuỗi "client_secret_post" trong auth method không phải secret).
        self.assertNotIn("client_secret", clients[0])
        self.assertNotIn("secret_scrypt", clients[0])
        self.assertNotIn("secret_scrypt", json.dumps(clients))
        self.assertEqual(clients[0]["machines"], [self.machine_id])
        self.assertEqual(clients[0]["tool_groups"], ["read"])
        # Endpoint cho Gemini có trong response.
        self.assertTrue(r.json()["mcp_url"].endswith("/mcp"))
        self.assertTrue(r.json()["authorize_url"].endswith("/oauth/authorize"))
        self.assertTrue(r.json()["token_url"].endswith("/oauth/token"))

    def test_dcr_register_public_client(self):
        r = self.client.post("/oauth/register", json={
            "client_name": "Gemini",
            "redirect_uris": [GOOGLE_REDIRECT],
            "grant_types": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_method": "none",
        })
        self.assertEqual(r.status_code, 201, r.text)
        body = r.json()
        self.assertTrue(body["client_id"].startswith("mango_oauth_"))
        self.assertNotIn("client_secret", body)
        self.assertEqual(body["token_endpoint_auth_method"], "none")
        self.assertEqual(body["redirect_uris"], [GOOGLE_REDIRECT])

    def test_dcr_rejects_bad_redirect(self):
        r = self.client.post("/oauth/register", json={
            "client_name": "Evil",
            "redirect_uris": ["http://evil.example.com/cb"],
            "grant_types": ["authorization_code"],
            "token_endpoint_auth_method": "none",
        })
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(r.json()["error"], "invalid_client_metadata")
        self.assertIn("redirect", r.json()["error_description"])

    # ----- Flow đầy đủ: client đăng ký tay -----
    def test_full_flow_pre_registered_client(self):
        created = self._create_oauth_client()
        tokens, _ = self._full_flow(created["client_id"],
                                    created["client_secret"])
        self.assertEqual(tokens["token_type"], "Bearer")
        self.assertEqual(tokens["expires_in"], 3600)
        self.assertTrue(tokens["access_token"].startswith("mango_at_"))
        self.assertTrue(tokens["refresh_token"].startswith("mango_rt_"))
        self.assertEqual(tokens["scope"], "read")
        # Gọi MCP bằng OAuth token: tools/list + machine_list chạy được.
        r = self._mcp(tokens["access_token"], "tools/list")
        self.assertEqual(r.status_code, 200, r.text)
        names = [t["name"] for t in r.json()["result"]["tools"]]
        self.assertIn("machine_list", names)
        r = self._mcp(tokens["access_token"], "tools/call",
                      {"name": "machine_list", "arguments": {}})
        self.assertEqual(r.status_code, 200, r.text)
        machines = json.loads(r.json()["result"]["content"][0]["text"])
        self.assertEqual([m["machine_id"] for m in machines["machines"]],
                         [self.machine_id])
        # Scope: token chỉ có read -> gọi tool control (powershell) bị chặn.
        r = self._mcp(tokens["access_token"], "tools/call",
                      {"name": "machine_call",
                       "arguments": {"machine_id": self.machine_id,
                                     "tool": "powershell", "args": {}}})
        self.assertEqual(r.status_code, 200)
        err = json.loads(r.json()["result"]["content"][0]["text"])
        self.assertEqual(err["error"], "TOOL_GROUP_DENIED")

    def test_full_flow_dynamic_client_with_basic_auth(self):
        r = self.client.post("/oauth/register", json={
            "client_name": "Gemini",
            "redirect_uris": [GOOGLE_REDIRECT],
            "grant_types": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_method": "none",
        })
        self.assertEqual(r.status_code, 201, r.text)
        client_id = r.json()["client_id"]
        # Consent: admin chọn máy + nhóm tool (client động chưa gắn máy).
        tokens, _ = self._full_flow(client_id, None,
                                    machines=self.machine_id,
                                    groups="read")
        r = self._mcp(tokens["access_token"], "tools/call",
                      {"name": "machine_list", "arguments": {}})
        self.assertEqual(r.status_code, 200, r.text)

    def test_token_exchange_with_basic_auth(self):
        created = self._create_oauth_client()
        tokens, _ = self._full_flow(created["client_id"],
                                    created["client_secret"],
                                    use_basic=True)
        self.assertTrue(tokens["access_token"].startswith("mango_at_"))

    # ----- PKCE / code dùng 1 lần / resource sai -----
    def test_pkce_wrong_verifier_rejected(self):
        created = self._create_oauth_client()
        url, verifier, params = self._authorize_url(created["client_id"])
        self.assertEqual(self.client.get(url).status_code, 200)
        r = self._consent(params)
        code = parse_qs(urlparse(self._redirect_target(r)).query)["code"][0]
        r = self._exchange_code(created["client_id"],
                                created["client_secret"], code,
                                "verifier-sai-hoan-toan-0123456789abcdef")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"], "invalid_grant")

    def test_code_single_use(self):
        created = self._create_oauth_client()
        url, verifier, params = self._authorize_url(created["client_id"])
        self.assertEqual(self.client.get(url).status_code, 200)
        r = self._consent(params)
        code = parse_qs(urlparse(self._redirect_target(r)).query)["code"][0]
        r1 = self._exchange_code(created["client_id"],
                                 created["client_secret"], code, verifier)
        self.assertEqual(r1.status_code, 200, r1.text)
        r2 = self._exchange_code(created["client_id"],
                                 created["client_secret"], code, verifier)
        self.assertEqual(r2.status_code, 400)
        self.assertEqual(r2.json()["error"], "invalid_grant")

    def test_authorize_wrong_resource_rejected(self):
        created = self._create_oauth_client()
        url, _, _ = self._authorize_url(
            created["client_id"], resource="https://evil.example.com/mcp")
        r = self.client.get(url, follow_redirects=False)
        self.assertEqual(r.status_code, 302)
        self.assertIn("invalid_target", r.headers["location"])

    def test_authorize_rejects_plain_pkce(self):
        created = self._create_oauth_client()
        url, _, params = self._authorize_url(created["client_id"])
        url = url.replace("code_challenge_method=S256",
                          "code_challenge_method=plain")
        r = self.client.get(url, follow_redirects=False)
        self.assertEqual(r.status_code, 302)
        self.assertIn("invalid_request", r.headers["location"])

    def test_authorize_long_state_accepted_and_echoed(self):
        # Gemini gui state >1024 ky tu (loi "state qua dai" 2026-12-15)
        # kem ky tu dac biet phai URL-encode khi echo lai.
        created = self._create_oauth_client(
            redirects=[GOOGLE_REDIRECT])
        long_state = ("GeminiState+/=&?#" * 300)[:4096]
        self.assertGreater(len(long_state), 1024)
        _, _, params = self._authorize_url(
            created["client_id"], redirect_uri=GOOGLE_REDIRECT,
            state=long_state)
        r = self.client.get("/oauth/authorize", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("Cho phép", r.text)
        r = self._consent(params)
        location = self._redirect_target(r)
        self.assertTrue(location.startswith(GOOGLE_REDIRECT), location[:200])
        qs = parse_qs(urlparse(location).query)
        self.assertIn("code", qs)
        self.assertEqual(qs["state"][0], long_state)

    def test_authorize_page_csp_allows_redirect_origin(self):
        # CSP form-action 'self' chan trinh duyet redirect ve Gemini sau
        # khi bam Cho phep (server da cap code, trang dung im 2026-12-16).
        # Trang authorize phai cho phep origin cua redirect_uri.
        created = self._create_oauth_client(redirects=[GOOGLE_REDIRECT])
        _, _, params = self._authorize_url(
            created["client_id"], redirect_uri=GOOGLE_REDIRECT)
        r = self.client.get("/oauth/authorize", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        csp = r.headers.get("content-security-policy", "")
        self.assertIn(
            "form-action 'self' https://oauth-redirect.googleusercontent.com",
            csp)
        # Checkbox may/nhom tool (client dong) phai nam trong form.
        form_at = r.text.index("<form")
        self.assertGreater(r.text.rindex("Cho phép"), form_at)

    def test_consent_returns_interstitial_not_form_redirect(self):
        # Redirect 302 thang tu form POST bi trinh duyet chan lang le
        # (Gemini 2026-12-16: server cap code ok 20:05, trang dung im
        # du CSP form-action da cho phep origin Google). Consent thanh
        # cong phai tra trang trung gian 200: meta refresh + JS + link
        # bam tay toi redirect_uri?code&state, cam cache/referrer.
        created = self._create_oauth_client(redirects=[GOOGLE_REDIRECT])
        _, _, params = self._authorize_url(
            created["client_id"], redirect_uri=GOOGLE_REDIRECT,
            state="S" * 1042)
        r = self._consent(params)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn("location", r.headers)
        self.assertIn('http-equiv="refresh"', r.text)
        self.assertIn("location.replace(", r.text)
        self.assertEqual(r.headers.get("cache-control"), "no-store")
        self.assertEqual(r.headers.get("referrer-policy"), "no-referrer")
        location = self._redirect_target(r)
        self.assertTrue(location.startswith(GOOGLE_REDIRECT), location[:200])
        qs = parse_qs(urlparse(location).query)
        self.assertIn("code", qs)
        self.assertEqual(qs["state"][0], "S" * 1042)
        # Tu choi (deny) cung qua trang trung gian, kem state.
        data = dict(params)
        data.update({"action": "consent", "csrf": self.csrf, "deny": "1"})
        r = self.client.post("/oauth/authorize", data=data,
                             follow_redirects=False)
        location = self._redirect_target(r)
        qs = parse_qs(urlparse(location).query)
        self.assertEqual(qs["error"][0], "access_denied")
        self.assertEqual(qs["state"][0], "S" * 1042)

    def test_authorize_error_redirect_includes_state(self):
        # RFC 6749 4.1.2.1: error redirect phai tra lai state; thieu
        # state Gemini dung voi 'The parameter "state" must be set'.
        created = self._create_oauth_client()
        long_state = ("ErrState+/=&" * 200)[:2048]
        _, _, params = self._authorize_url(
            created["client_id"], state=long_state,
            resource="https://evil.example.com/mcp")
        r = self.client.get("/oauth/authorize", params=params,
                            follow_redirects=False)
        self.assertEqual(r.status_code, 302)
        qs = parse_qs(urlparse(r.headers["location"]).query)
        self.assertEqual(qs["error"][0], "invalid_target")
        self.assertEqual(qs["state"][0], long_state)

    def test_authorize_state_too_long_still_echoes_state(self):
        created = self._create_oauth_client()
        huge_state = "x" * 17000
        _, _, params = self._authorize_url(
            created["client_id"], state=huge_state)
        r = self.client.get("/oauth/authorize", params=params,
                            follow_redirects=False)
        self.assertEqual(r.status_code, 302)
        qs = parse_qs(urlparse(r.headers["location"]).query)
        self.assertEqual(qs["error"][0], "invalid_request")
        self.assertEqual(qs["state"][0], huge_state)

    # ----- Refresh xoay token / hết hạn / thu hồi -----
    def test_refresh_token_rotation(self):
        created = self._create_oauth_client()
        tokens, _ = self._full_flow(created["client_id"],
                                    created["client_secret"])
        old_refresh = tokens["refresh_token"]
        r = self.client.post("/oauth/token", data={
            "grant_type": "refresh_token", "refresh_token": old_refresh,
            "client_id": created["client_id"],
            "client_secret": created["client_secret"],
        })
        self.assertEqual(r.status_code, 200, r.text)
        new_tokens = r.json()
        self.assertNotEqual(new_tokens["access_token"], tokens["access_token"])
        self.assertNotEqual(new_tokens["refresh_token"], old_refresh)
        # Refresh token cũ đã bị xoay -> dùng lại bị từ chối.
        r = self.client.post("/oauth/token", data={
            "grant_type": "refresh_token", "refresh_token": old_refresh,
            "client_id": created["client_id"],
            "client_secret": created["client_secret"],
        })
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"], "invalid_grant")
        # Access token mới vẫn chạy.
        r = self._mcp(new_tokens["access_token"], "tools/list")
        self.assertEqual(r.status_code, 200)

    def test_expired_access_token_401(self):
        created = self._create_oauth_client()
        tokens, _ = self._full_flow(created["client_id"],
                                    created["client_secret"])
        # Làm token hết hạn bằng cách sửa trực tiếp store (giả lập).
        from mangoserver.security import sha256
        for rec in self.app.state.oauth.store.data["access_tokens"]:
            if rec["token_sha256"] == sha256(tokens["access_token"]):
                rec["expires_at"] = 0
        self.app.state.oauth.store.save()
        r = self._mcp(tokens["access_token"], "tools/list")
        self.assertEqual(r.status_code, 401)

    def test_revoke_endpoint(self):
        created = self._create_oauth_client()
        tokens, _ = self._full_flow(created["client_id"],
                                    created["client_secret"])
        r = self.client.post("/oauth/revoke", data={
            "token": tokens["refresh_token"],
            "client_id": created["client_id"],
            "client_secret": created["client_secret"],
        })
        self.assertEqual(r.status_code, 200)
        # Refresh token đã thu hồi -> không đổi được token mới.
        r = self.client.post("/oauth/token", data={
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": created["client_id"],
            "client_secret": created["client_secret"],
        })
        self.assertEqual(r.status_code, 400)

    def test_delete_client_kills_tokens(self):
        created = self._create_oauth_client()
        tokens, _ = self._full_flow(created["client_id"],
                                    created["client_secret"])
        r = self._mcp(tokens["access_token"], "tools/list")
        self.assertEqual(r.status_code, 200)
        r = self.client.post(
            "/api/oauth-clients/" + created["client_id"] + "/delete",
            json={}, headers=self._headers())
        self.assertEqual(r.status_code, 200)
        r = self._mcp(tokens["access_token"], "tools/list")
        self.assertEqual(r.status_code, 401)

    # ----- Tương thích ngược + settings -----
    def test_legacy_agent_token_still_works(self):
        r = self._mcp(self.legacy_token, "tools/list")
        self.assertEqual(r.status_code, 200, r.text)
        names = [t["name"] for t in r.json()["result"]["tools"]]
        self.assertIn("machine_list", names)

    def test_oauth_settings(self):
        r = self.client.get("/api/oauth-settings")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["public_base_url"],
                         "https://your-server.example.com")
        r = self.client.post("/api/oauth-settings",
                             json={"public_base_url": "http://nope.example.com"},
                             headers=self._headers())
        self.assertEqual(r.status_code, 400)
        r = self.client.post(
            "/api/oauth-settings",
            json={"public_base_url": "https://example.com"},
            headers=self._headers())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["public_base_url"], "https://example.com")
        # Metadata đổi theo URL mới.
        r = self.client.get("/.well-known/oauth-authorization-server")
        self.assertTrue(r.json()["issuer"] == "https://example.com")


    # ----- Sua quyen token (1.3.1) -----
    def test_update_oauth_client_permissions_applies_to_live_tokens(self):
        # Tao client chi co admin (giong Gemini_who), cap token, roi
        # sua quyen thanh du 4 nhom: access token dang song + refresh
        # phai nhan quyen moi ngay, secret giu nguyen.
        created = self._create_oauth_client(
            name="Gemini_who", machines=["*"], groups=["admin"])
        cid = created["client_id"]
        # authorize scope du 4 nhom, granted chi admin (giao voi groups)
        url, verifier, params = self._authorize_url(
            cid, scope="read%20control%20files%20admin")
        params["scope"] = "read control files admin"
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200, r.text)
        r = self._consent(params)
        location = self._redirect_target(r)
        code = parse_qs(urlparse(location).query)["code"][0]
        r = self._exchange_code(cid, created["client_secret"], code, verifier)
        self.assertEqual(r.status_code, 200, r.text)
        tokens = r.json()
        self.assertEqual(tokens["scope"], "admin")
        secret_before = self.app.state.oauth.get_client(cid)["secret_scrypt"]
        r = self.client.post(
            "/api/oauth-clients/" + cid + "/update",
            json={"name": "Gemini_who", "machines": ["*"],
                  "tool_groups": ["read", "control", "files", "admin"],
                  "redirect_uris": [VERTEX_REDIRECT]},
            headers=self._headers())
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["record"]["tool_groups"],
                         ["read", "control", "files", "admin"])
        self.assertGreaterEqual(r.json()["tokens_updated"], 2)
        self.assertEqual(
            self.app.state.oauth.get_client(cid)["secret_scrypt"],
            secret_before)
        # Access token cu dung duoc ngay voi quyen moi (snapshot da sua)
        verified = self.app.state.oauth.verify_access_token(
            tokens["access_token"])
        self.assertIsNotNone(verified)
        self.assertEqual(verified[0]["tool_groups"],
                         ["read", "control", "files", "admin"])
        self.assertEqual(verified[0]["machines"], ["*"])
        # Refresh cung ra scope moi
        r = self.client.post("/oauth/token", data={
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": cid, "client_secret": created["client_secret"],
            "resource": MCP_URL})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["scope"], "read control files admin")
        # Audit co su kien update, khong chua secret
        events = self.app.state.audit.read_last(50)
        upd = [e for e in events
               if e["event"] == "dashboard.oauth_client_update"]
        self.assertEqual(len(upd), 1)
        self.assertEqual(upd[0]["old_tool_groups"], ["admin"])
        self.assertNotIn(created["client_secret"], json.dumps(upd))

    def test_update_oauth_client_validation_and_auth(self):
        created = self._create_oauth_client()
        cid = created["client_id"]
        # Khong CSRF -> 403; chua dang nhap -> 401 (client moi)
        r = self.client.post("/api/oauth-clients/" + cid + "/update",
                             json={"tool_groups": ["read"]})
        self.assertEqual(r.status_code, 403)
        anon = TestClient(self.app, raise_server_exceptions=False)
        r = anon.post("/api/oauth-clients/" + cid + "/update",
                      json={"tool_groups": ["read"]})
        self.assertEqual(r.status_code, 401)
        # Nhom tool sai / rong / may rong -> 400, quyen cu giu nguyen
        for body in ({"tool_groups": ["root"]}, {"tool_groups": []},
                     {"machines": []}, {"name": "  "},
                     {"redirect_uris": ["http://evil.example.com/cb"]}):
            r = self.client.post("/api/oauth-clients/" + cid + "/update",
                                 json=body, headers=self._headers())
            self.assertEqual(r.status_code, 400, (body, r.text))
        rec = self.app.state.oauth.get_client(cid)
        self.assertEqual(rec["tool_groups"], ["read"])
        # Client khong ton tai -> 404
        r = self.client.post("/api/oauth-clients/khong-co/update",
                             json={"tool_groups": ["read"]},
                             headers=self._headers())
        self.assertEqual(r.status_code, 404)

    def test_update_agent_token_permissions(self):
        rec, token = self.app.state.auth.create_agent_token(
            "agent-x", ["*"], ["admin"])
        hash_before = [t for t in self.app.state.auth.store.data["agent_tokens"]
                       if t["id"] == rec["id"]][0]["token_sha256"]
        r = self.client.post(
            "/api/agent-tokens/" + rec["id"] + "/update",
            json={"name": "agent-x2", "machines": [self.machine_id],
                  "tool_groups": ["read", "files"]},
            headers=self._headers())
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["record"]["tool_groups"], ["read", "files"])
        self.assertEqual(r.json()["record"]["machines"], [self.machine_id])
        # Token cu van dung duoc, quyen moi doc truc tiep
        verified = self.app.state.auth.verify_agent_token(token)
        self.assertEqual(verified["tool_groups"], ["read", "files"])
        stored = [t for t in self.app.state.auth.store.data["agent_tokens"]
                  if t["id"] == rec["id"]][0]
        self.assertEqual(stored["token_sha256"], hash_before)
        # Validation + auth
        r = self.client.post("/api/agent-tokens/" + rec["id"] + "/update",
                             json={"tool_groups": ["root"]},
                             headers=self._headers())
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/agent-tokens/" + rec["id"] + "/update",
                             json={"tool_groups": ["read"]})
        self.assertEqual(r.status_code, 403)
        r = self.client.post("/api/agent-tokens/khong-co/update",
                             json={"tool_groups": ["read"]},
                             headers=self._headers())
        self.assertEqual(r.status_code, 404)
        events = self.app.state.audit.read_last(50)
        upd = [e for e in events
               if e["event"] == "dashboard.agent_token_update"]
        self.assertEqual(len(upd), 1)
        self.assertEqual(upd[0]["old_tool_groups"], ["admin"])
        self.assertNotIn(token, json.dumps(upd))



if __name__ == "__main__":
    unittest.main()


class ClaudeConnectorTestCase(OAuthTestCase):
    CLAUDE_REDIRECT = "https://claude.ai/api/mcp/auth_callback"

    def test_claude_manual_client_empty_redirects(self):
        created = self._create_oauth_client(
            name="Claude_Hongthuy", groups=["read", "control", "files", "admin"],
            redirects=[])
        url, verifier, params = self._authorize_url(
            created["client_id"], redirect_uri=self.CLAUDE_REDIRECT,
            scope="read control files admin offline_access")
        # _authorize_url nối query thô: scope có khoảng trắng cần encode.
        url = url.replace("scope=read control files admin offline_access",
                          "scope=read+control+files+admin+offline_access")
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("claude.ai", r.text)
        r = self._consent(params)
        location = self._redirect_target(r)
        q = parse_qs(urlparse(location).query)
        self.assertTrue(location.startswith(self.CLAUDE_REDIRECT), location)
        self.assertEqual(q["iss"][0], "https://your-server.example.com")
        r = self._exchange_code(created["client_id"], created["client_secret"],
                                q["code"][0], verifier,
                                redirect_uri=self.CLAUDE_REDIRECT)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("offline_access", r.json()["scope"])
        r = self._mcp(r.json()["access_token"], "tools/list")
        self.assertEqual(r.status_code, 200, r.text)

    def test_claude_dcr_and_discovery_methods(self):
        r = self.client.post("/oauth/register", json={
            "client_name": "Claude",
            "redirect_uris": [self.CLAUDE_REDIRECT],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "scope": "read control files admin offline_access",
            "token_endpoint_auth_method": "none",
        })
        self.assertEqual(r.status_code, 201, r.text)
        self.assertIn("offline_access", r.json()["scope"])
        for method in ("GET", "DELETE"):
            r = self.client.request(method, "/mcp")
            self.assertEqual(r.status_code, 401, (method, r.text))
            self.assertIn("resource_metadata=",
                          r.headers.get("www-authenticate", ""))
            self.assertIn("offline_access",
                          r.headers.get("www-authenticate", ""))
        r = self.client.options("/mcp")
        self.assertEqual(r.status_code, 204)
        self.assertIn("Authorization",
                      r.headers.get("access-control-allow-headers", ""))
        # Discovery không token nhiều lần không bị rate-limit khóa.
        for _ in range(15):
            r = self._mcp(None, "initialize")
            self.assertEqual(r.status_code, 401)
        # URL domain-only: metadata gốc resource = domain, POST / 401.
        r = self.client.get("/.well-known/oauth-protected-resource")
        self.assertEqual(r.json()["resource"],
                         "https://your-server.example.com")
        r = self.client.post("/", json={"jsonrpc": "2.0", "id": 1,
                                        "method": "initialize", "params": {}})
        self.assertEqual(r.status_code, 401, r.text)
