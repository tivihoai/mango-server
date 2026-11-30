"""Test 1.2.2 — Enroll bằng mã đăng ký (§3.1, R1): đường enroll bằng URL
không cần mã (/api/enroll-request) ĐÃ XÓA. Máy mới chỉ enroll được bằng
mã đăng ký 1 lần (24h). Thêm giới hạn: tối đa 20 máy pending cùng lúc,
rate-limit cả enroll thành công theo IP, cảnh báo tên trùng.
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


class TestEnrollRequest(unittest.TestCase):
    def _login(self, client):
        r = client.post("/api/login", json={"password": "test-admin-password"})
        if r.status_code == 200:
            client.headers["X-CSRF-Token"] = r.json().get("csrf_token", "")
        return r

    def test_enroll_request_closed(self):
        # Đường enroll bằng URL không còn tồn tại (404, không còn 200).
        client, _ = _client()
        r = client.post("/api/enroll-request", json={
            "machine_name": "PC-moi", "version": "0.14.2"})
        self.assertEqual(r.status_code, 404)
        r = client.post("/api/enroll-request", json={"machine_name": "PC"})
        self.assertEqual(r.status_code, 404)

    def test_enroll_by_token_ok(self):
        client, app = _client()
        self._login(client)
        token = _enroll_token(client)
        r = client.post("/api/enroll", json={
            "enrollment_token": token, "machine_name": "PC-moi",
            "version": "0.14.2", "client_version": "1.1.0",
            "allowed_tools": ["mango_status", "screenshot"]})
        self.assertEqual(r.status_code, 200, r.text[:300])
        body = r.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["status"], "pending")
        machine_id = body["machine_id"]
        secret = body["secret"]
        self.assertTrue(machine_id.startswith("mango_"))
        rec = app.state.registry.get(machine_id)
        self.assertIsNotNone(rec)
        self.assertEqual(rec["status"], "pending")
        # Secret thô không lưu trong registry.json; audit không chứa secret.
        raw = open(app.state.registry.store.path, encoding="utf-8").read()
        self.assertNotIn(secret, raw)
        audit_raw = open(app.state.audit.path, encoding="utf-8").read()
        self.assertNotIn(secret, audit_raw)
        self.assertIn("enroll.ok", audit_raw)
        # Credential dùng được để xác thực máy.
        self.assertIsNotNone(app.state.registry.verify_machine(machine_id, secret))

    def test_enroll_without_token_rejected(self):
        # Enroll không có mã -> 401 (không còn đường nào enroll mà
        # không cần mã).
        client, _ = _client()
        r = client.post("/api/enroll", json={"machine_name": "PC"})
        self.assertEqual(r.status_code, 401)
        r = client.post("/api/enroll", json={})
        self.assertEqual(r.status_code, 401)

    def test_enroll_token_used_once(self):
        client, _ = _client()
        self._login(client)
        token = _enroll_token(client)
        r = client.post("/api/enroll", json={
            "enrollment_token": token, "machine_name": "may-01-cu",
            "version": "0.14.2"})
        self.assertEqual(r.status_code, 200)
        # Mã đã dùng thì không enroll được nữa.
        r = client.post("/api/enroll", json={
            "enrollment_token": token, "machine_name": "PC-khac",
            "version": "0.14.2"})
        self.assertEqual(r.status_code, 401)

    def test_pending_limit(self):
        # Mặc định tối đa 20 máy pending cùng lúc; máy thứ 21 -> 429.
        client, app = _client()
        self._login(client)
        for i in range(20):
            token = _enroll_token(client, f"may-{i}")
            r = client.post("/api/enroll", json={
                "enrollment_token": token, "machine_name": f"may-{i}"})
            self.assertEqual(r.status_code, 200, f"lan {i}: {r.text[:200]}")
        self.assertEqual(app.state.registry.pending_count(), 20)
        token = _enroll_token(client, "may-21")
        r = client.post("/api/enroll", json={
            "enrollment_token": token, "machine_name": "may-21"})
        self.assertEqual(r.status_code, 429)
        # Duyệt 1 máy -> còn 19 pending -> enroll được lại.
        mid = app.state.registry.list_public()[0]["machine_id"]
        r = client.post(f"/api/machines/{mid}/approve", json={})
        self.assertEqual(r.status_code, 200)
        token = _enroll_token(client, "may-22")
        r = client.post("/api/enroll", json={
            "enrollment_token": token, "machine_name": "may-22"})
        self.assertEqual(r.status_code, 200)

    def test_enroll_success_rate_limited(self):
        # Enroll thành công quá 30 lần / giờ / IP -> 429 (kể cả khi
        # mã hợp lệ — chống đăng ký ồ ạt máy giả). Duyệt xen kẽ để
        # không chạm giới hạn 20 máy pending cùng lúc.
        client, _ = _client()
        self._login(client)
        for i in range(30):
            token = _enroll_token(client, f"may-{i}")
            r = client.post("/api/enroll", json={
                "enrollment_token": token, "machine_name": f"may-{i}"})
            self.assertEqual(r.status_code, 200, f"lan {i}: {r.text[:200]}")
            if (i + 1) % 10 == 0:
                for m in client.get("/api/machines").json()["machines"]:
                    if m["status"] == "pending":
                        client.post(f"/api/machines/{m['machine_id']}/approve",
                                    json={})
        token = _enroll_token(client, "may-31")
        r = client.post("/api/enroll", json={
            "enrollment_token": token, "machine_name": "may-31"})
        self.assertEqual(r.status_code, 429)

    def test_duplicate_name_warning(self):
        # 2 máy cùng tên -> máy thứ 2 được cảnh báo duplicate_name,
        # dashboard liệt kê tên trùng.
        client, app = _client()
        self._login(client)
        token = _enroll_token(client, "a")
        r = client.post("/api/enroll", json={
            "enrollment_token": token, "machine_name": "PC-trung"})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json().get("duplicate_name"))
        token = _enroll_token(client, "b")
        r = client.post("/api/enroll", json={
            "enrollment_token": token, "machine_name": "PC-trung"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json().get("duplicate_name"))
        r = client.get("/api/machines")
        self.assertEqual(r.status_code, 200)
        self.assertIn("PC-trung", r.json()["duplicate_names"])


if __name__ == "__main__":
    unittest.main()
