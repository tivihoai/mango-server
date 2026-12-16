"""Test enroll máy mới — 1.3.2: KHÔNG cần mã đăng ký.

Máy cài client xong tự enroll qua /api/enroll (không gửi
enrollment_token, hoặc gửi rỗng) và nằm ở trạng thái pending chờ
quản trị viên duyệt trên dashboard; chưa duyệt thì machine_call bị
chặn (MACHINE_NOT_APPROVED). Client cũ vẫn gửi mã đăng ký thì mã
phải hợp lệ và bị tiêu thụ 1 lần như trước (tương thích ngược);
mã sai/hết hạn/đã dùng -> 401, không âm thầm cho qua thành enroll
không mã. Giới hạn giữ nguyên: tối đa 20 máy pending cùng lúc,
rate-limit enroll thành công theo IP, cảnh báo tên trùng, audit
enroll.ok/enroll.failed kèm client_ip + codeless.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))

from starlette.testclient import TestClient

from mangoserver.app import build_app


def _client():
    tmp = tempfile.mkdtemp()
    app = build_app(tmp)
    app.state.auth.set_admin_password("test-admin-password")
    return TestClient(app), app


def _enroll_token(client, label="may-01"):
    r = client.post("/api/enrollment", json={"label": label})
    assert r.status_code == 200, r.text[:200]
    return r.json()["token"]


def _audit_entries(app, event):
    return [e for e in app.state.audit.read_last(500)
            if e.get("event") == event]


class TestEnrollCodeless(unittest.TestCase):
    def _login(self, client):
        r = client.post("/api/login", json={"password": "test-admin-password"})
        if r.status_code == 200:
            client.headers["X-CSRF-Token"] = r.json().get("csrf_token", "")
        return r

    def test_enroll_request_closed(self):
        # Đường enroll bằng URL cũ (/api/enroll-request) vẫn không tồn
        # tại; enroll không mã đi qua /api/enroll.
        client, _ = _client()
        r = client.post("/api/enroll-request", json={
            "machine_name": "PC-moi", "version": "0.14.2"})
        self.assertEqual(r.status_code, 404)

    def test_enroll_without_token_pending(self):
        # Không gửi mã -> enroll được, máy pending chờ duyệt.
        client, app = _client()
        r = client.post("/api/enroll", json={
            "machine_name": "PC-moi", "version": "0.15.0",
            "client_version": "2.2.1"})
        self.assertEqual(r.status_code, 200, r.text[:300])
        body = r.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["status"], "pending")
        self.assertTrue(body["codeless"])
        machine_id = body["machine_id"]
        secret = body["secret"]
        self.assertTrue(machine_id.startswith("mango_"))
        rec = app.state.registry.get(machine_id)
        self.assertIsNotNone(rec)
        self.assertEqual(rec["status"], "pending")
        # IP lúc enroll được lưu để dashboard hiện cạnh máy pending.
        self.assertTrue(rec["last_ip"])
        self.assertGreater(rec["created_at"], 0)
        # Secret thô không lưu trong registry.json; audit không chứa
        # secret nhưng có client_ip + codeless=True.
        raw = open(app.state.registry.store.path, encoding="utf-8").read()
        self.assertNotIn(secret, raw)
        audit_raw = open(app.state.audit.path, encoding="utf-8").read()
        self.assertNotIn(secret, audit_raw)
        ok_entries = _audit_entries(app, "enroll.ok")
        self.assertEqual(len(ok_entries), 1)
        self.assertTrue(ok_entries[0]["codeless"])
        self.assertEqual(ok_entries[0]["machine_name"], "PC-moi")
        self.assertTrue(ok_entries[0]["client_ip"])
        # Credential dùng được để xác thực máy (heartbeat), nhưng máy
        # vẫn pending.
        self.assertIsNotNone(app.state.registry.verify_machine(machine_id, secret))

    def test_enroll_empty_token_is_codeless(self):
        # Mã rỗng / toàn khoảng trắng / null = không mã.
        client, app = _client()
        for i, token in enumerate(("", "   ", None)):
            r = client.post("/api/enroll", json={
                "enrollment_token": token, "machine_name": f"PC-{i}"})
            self.assertEqual(r.status_code, 200, r.text[:200])
            self.assertTrue(r.json()["codeless"])
        self.assertEqual(app.state.registry.pending_count(), 3)

    def test_pending_machine_call_blocked_then_approved(self):
        # Máy pending không gọi được machine_call qua MCP; duyệt xong
        # thì qua được cổng duyệt (lỗi chuyển thành MACHINE_OFFLINE
        # vì máy test không nối WS).
        client, app = _client()
        _, agent_token = app.state.auth.create_agent_token(
            "test-agent", ["*"], ["read", "control", "files", "admin"])
        r = client.post("/api/enroll", json={"machine_name": "PC-cho-duyet"})
        self.assertEqual(r.status_code, 200)
        machine_id = r.json()["machine_id"]

        def machine_call():
            return client.post("/mcp", json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "machine_call", "arguments": {
                    "machine_id": machine_id, "tool": "mango_status",
                    "args": {}}}},
                headers={"Authorization": f"Bearer {agent_token}"})

        r = machine_call()
        self.assertEqual(r.status_code, 200)
        self.assertIn("MACHINE_NOT_APPROVED", r.text)
        # Dashboard call cũng chặn máy pending (403).
        self._login(client)
        r = client.post(f"/api/machines/{machine_id}/call",
                        json={"tool": "mango_status", "args": {}})
        self.assertEqual(r.status_code, 403)
        # Duyệt trên dashboard -> không còn bị chặn vì chưa duyệt.
        r = client.post(f"/api/machines/{machine_id}/approve", json={})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(app.state.registry.get(machine_id)["status"],
                         "approved")
        r = machine_call()
        self.assertNotIn("MACHINE_NOT_APPROVED", r.text)
        self.assertIn("MACHINE_OFFLINE", r.text)

    def test_enroll_by_token_ok(self):
        # Client cũ gửi mã hợp lệ: vẫn enroll được, mã bị tiêu thụ,
        # audit codeless=False.
        client, app = _client()
        self._login(client)
        token = _enroll_token(client)
        r = client.post("/api/enroll", json={
            "enrollment_token": token, "machine_name": "PC-cu",
            "version": "0.14.2", "client_version": "1.1.0",
            "allowed_tools": ["mango_status", "screenshot"]})
        self.assertEqual(r.status_code, 200, r.text[:300])
        body = r.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["status"], "pending")
        self.assertFalse(body["codeless"])
        rec = app.state.registry.get(body["machine_id"])
        self.assertEqual(rec["status"], "pending")
        self.assertTrue(rec["last_ip"])
        ok_entries = _audit_entries(app, "enroll.ok")
        self.assertEqual(len(ok_entries), 1)
        self.assertFalse(ok_entries[0]["codeless"])
        self.assertTrue(ok_entries[0]["client_ip"])

    def test_enroll_invalid_token_rejected(self):
        # Có gửi mã mà mã sai -> 401, KHÔNG cho qua thành codeless,
        # không tạo máy, audit enroll.failed kèm IP.
        client, app = _client()
        r = client.post("/api/enroll", json={
            "enrollment_token": "ma-sai-hoan-toan",
            "machine_name": "PC-gia"})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(app.state.registry.list_public(), [])
        failed = _audit_entries(app, "enroll.failed")
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["error_code"],
                         "INVALID_ENROLLMENT_TOKEN")
        self.assertFalse(failed[0]["codeless"])
        self.assertTrue(failed[0]["client_ip"])

    def test_enroll_token_used_once(self):
        client, _ = _client()
        self._login(client)
        token = _enroll_token(client)
        r = client.post("/api/enroll", json={
            "enrollment_token": token, "machine_name": "may-01-cu",
            "version": "0.14.2"})
        self.assertEqual(r.status_code, 200)
        # Mã đã dùng thì gửi lại bị 401 (không rơi xuống codeless).
        r = client.post("/api/enroll", json={
            "enrollment_token": token, "machine_name": "PC-khac",
            "version": "0.14.2"})
        self.assertEqual(r.status_code, 401)

    def test_pending_limit_codeless(self):
        # Tối đa 20 máy pending cùng lúc; máy thứ 21 -> 429 kể cả
        # enroll không mã. Duyệt 1 máy thì enroll được lại.
        client, app = _client()
        self._login(client)
        for i in range(20):
            r = client.post("/api/enroll", json={"machine_name": f"may-{i}"})
            self.assertEqual(r.status_code, 200, f"lan {i}: {r.text[:200]}")
        self.assertEqual(app.state.registry.pending_count(), 20)
        r = client.post("/api/enroll", json={"machine_name": "may-21"})
        self.assertEqual(r.status_code, 429)
        failed = _audit_entries(app, "enroll.failed")
        self.assertTrue(any(e["error_code"] == "PENDING_LIMIT"
                            and e["codeless"] and e["client_ip"]
                            for e in failed))
        mid = app.state.registry.list_public()[0]["machine_id"]
        r = client.post(f"/api/machines/{mid}/approve", json={})
        self.assertEqual(r.status_code, 200)
        r = client.post("/api/enroll", json={"machine_name": "may-22"})
        self.assertEqual(r.status_code, 200)

    def test_enroll_success_rate_limited(self):
        # Enroll thành công quá 30 lần / giờ / IP -> 429 (kể cả không
        # mã — chống đăng ký ồ ạt máy giả). Duyệt xen kẽ để không chạm
        # giới hạn 20 máy pending cùng lúc.
        client, _ = _client()
        self._login(client)
        for i in range(30):
            r = client.post("/api/enroll", json={"machine_name": f"may-{i}"})
            self.assertEqual(r.status_code, 200, f"lan {i}: {r.text[:200]}")
            if (i + 1) % 10 == 0:
                for m in client.get("/api/machines").json()["machines"]:
                    if m["status"] == "pending":
                        client.post(f"/api/machines/{m['machine_id']}/approve",
                                    json={})
        r = client.post("/api/enroll", json={"machine_name": "may-31"})
        self.assertEqual(r.status_code, 429)

    def test_duplicate_name_warning(self):
        # 2 máy cùng tên (enroll không mã) -> máy thứ 2 được cảnh báo
        # duplicate_name, dashboard liệt kê tên trùng.
        client, _ = _client()
        self._login(client)
        r = client.post("/api/enroll", json={"machine_name": "PC-trung"})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json().get("duplicate_name"))
        r = client.post("/api/enroll", json={"machine_name": "PC-trung"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json().get("duplicate_name"))
        r = client.get("/api/machines")
        self.assertEqual(r.status_code, 200)
        self.assertIn("PC-trung", r.json()["duplicate_names"])
        # Máy pending trong danh sách có tên/IP/thời gian đăng ký để
        # admin đối chiếu trước khi duyệt.
        pending = [m for m in r.json()["machines"]
                   if m["status"] == "pending"]
        self.assertEqual(len(pending), 2)
        for m in pending:
            self.assertEqual(m["name"], "PC-trung")
            self.assertTrue(m["last_ip"])
            self.assertGreater(m["created_at"], 0)

    def test_dashboard_no_enrollment_code_ui(self):
        # Dashboard 1.3.2: không còn tab/nút tạo mã đăng ký, có nút
        # máy chờ duyệt + hướng dẫn thêm máy không cần mã.
        client, _ = _client()
        r = client.get("/dashboard")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("tab-enroll", r.text)
        self.assertNotIn("createEnroll", r.text)
        self.assertNotIn("loadEnroll", r.text)
        self.assertNotIn("Tạo mã mới", r.text)
        self.assertIn("Máy chờ duyệt", r.text)
        self.assertIn("Không cần mã đăng ký", r.text)
        self.assertIn("showPending", r.text)


if __name__ == "__main__":
    unittest.main()
