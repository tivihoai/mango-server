"""Test Server 1.2.2 — bao mat: chong brute-force login, CSRF, header
bao mat, ky so goi nang cap, tu xoay secret cua may.

Chay: .venv/bin/python tests/run_tests.py (hoac pytest file nay).
"""
import base64
import hashlib
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "client-2.0", "client"))

from starlette.testclient import TestClient

from mangoclient.ed25519_verify import verify_package
from mangoserver.app import build_app
from mangoserver.packages import PackageSigner

FAKE_ZIP = b"PK\x03\x04FAKE-ZIP-CONTENT-1.2.2"


def _client():
    tmp = tempfile.mkdtemp()
    app = build_app(tmp)
    app.state.auth.set_admin_password("test-admin-password")
    return TestClient(app), app


def _login(client):
    r = client.post("/api/login", json={"password": "test-admin-password"})
    assert r.status_code == 200, r.text[:200]
    client.headers["X-CSRF-Token"] = r.json().get("csrf_token", "")
    return r.json().get("csrf_token", "")


def _enroll_machine(client, name="may-01"):
    r = client.post("/api/enrollment", json={"label": name})
    assert r.status_code == 200, r.text[:200]
    token = r.json()["token"]
    r = client.post("/api/enroll", json={"enrollment_token": token,
                                         "machine_name": name})
    assert r.status_code == 200, r.text[:200]
    return r.json()["machine_id"], r.json()["secret"]


class TestLoginRateLimit(unittest.TestCase):
    def test_5_wrong_then_locked_15min(self):
        client, _ = _client()
        for _ in range(5):
            r = client.post("/api/login", json={"password": "sai"})
            self.assertEqual(r.status_code, 401)
        r = client.post("/api/login", json={"password": "sai"})
        self.assertEqual(r.status_code, 429)
        # Ca mat khau dung cung bi chan khi dang khoa.
        r = client.post("/api/login", json={"password": "test-admin-password"})
        self.assertEqual(r.status_code, 429)

    def test_success_clears_failures(self):
        client, _ = _client()
        for _ in range(4):
            client.post("/api/login", json={"password": "sai"})
        r = client.post("/api/login", json={"password": "test-admin-password"})
        self.assertEqual(r.status_code, 200)
        # Sau khi dang nhap dung, 4 lan sai nua van chua khoa.
        for _ in range(4):
            r = client.post("/api/login", json={"password": "sai"})
            self.assertEqual(r.status_code, 401)


class TestCsrf(unittest.TestCase):
    def test_post_without_csrf_rejected(self):
        client, _ = _client()
        _login(client)
        # Xoa header CSRF mac dinh -> POST bi 403.
        del client.headers["X-CSRF-Token"]
        r = client.post("/api/enrollment", json={"label": "x"})
        self.assertEqual(r.status_code, 403)
        # GET thi khong can CSRF.
        r = client.get("/api/machines")
        self.assertEqual(r.status_code, 200)

    def test_post_with_csrf_ok(self):
        client, _ = _client()
        _login(client)
        r = client.post("/api/enrollment", json={"label": "x"})
        self.assertEqual(r.status_code, 200)

    def test_post_without_login_still_401(self):
        client, _ = _client()
        r = client.post("/api/enrollment", json={"label": "x"})
        self.assertEqual(r.status_code, 401)

    def test_login_returns_csrf_token(self):
        client, _ = _client()
        r = client.post("/api/login", json={"password": "test-admin-password"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json().get("csrf_token"))


class TestSecurityHeaders(unittest.TestCase):
    def test_headers_present(self):
        client, _ = _client()
        r = client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Content-Security-Policy", r.headers)
        self.assertIn("frame-ancestors 'none'",
                      r.headers["Content-Security-Policy"])
        self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertIn("max-age=31536000",
                      r.headers.get("Strict-Transport-Security", ""))


class TestPackageSigning(unittest.TestCase):
    def test_upload_signs_package(self):
        client, app = _client()
        _login(client)
        r = client.post("/api/packages",
                        files={"file": ("client-2.2.1.zip", FAKE_ZIP,
                                        "application/zip")},
                        data={"version": "2.2.1", "requires_restart": "false",
                              "note": "test"})
        self.assertEqual(r.status_code, 200, r.text[:300])
        pkg = r.json()["package"]
        self.assertEqual(pkg["sha256"], hashlib.sha256(FAKE_ZIP).hexdigest())
        sig = pkg.get("signature", "")
        self.assertTrue(sig)
        # Verify bang khoa cong khai cua Server (ca 2 phia).
        pem = app.state.signer.public_key_pem()
        self.assertTrue(PackageSigner.verify(pem, "2.2.1", pkg["sha256"], sig))
        self.assertTrue(verify_package(pem, "2.2.1", pkg["sha256"], sig))
        # Chu ky cua ban khac khong dung duoc cho ban nay.
        self.assertFalse(verify_package(pem, "2.2.2", pkg["sha256"], sig))

    def test_signing_key_endpoint_public(self):
        client, app = _client()
        r = client.get("/api/packages/signing-key")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["public_key_pem"],
                         app.state.signer.public_key_pem())

    def test_download_carries_signature_header(self):
        client, _ = _client()
        _login(client)
        mid, secret = _enroll_machine(client)
        client.post("/api/packages",
                    files={"file": ("client-2.2.1.zip", FAKE_ZIP,
                                    "application/zip")},
                    data={"version": "2.2.1", "requires_restart": "false",
                          "note": "test"})
        r = client.get("/api/packages/2.2.1/download",
                       headers={"Authorization": f"Bearer {mid}.{secret}"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.headers.get("X-Mango-Signature"))
        self.assertEqual(r.content, FAKE_ZIP)


class TestRotateSecretSelf(unittest.TestCase):
    def test_rotate_self_and_grace(self):
        client, app = _client()
        _login(client)
        mid, old_secret = _enroll_machine(client)
        reg = app.state.registry
        # May tu xoay secret bang credential hien tai.
        r = client.post("/api/machine/rotate-secret", headers={
            "Authorization": f"Bearer {mid}.{old_secret}"}, json={})
        self.assertEqual(r.status_code, 200, r.text[:300])
        new_secret = r.json()["secret"]
        self.assertNotEqual(new_secret, old_secret)
        # Secret moi xac thuc duoc; secret cu van duoc trong grace 24h.
        rec, via_prev = reg.verify_machine_grace(mid, new_secret)
        self.assertIsNotNone(rec)
        self.assertFalse(via_prev)
        rec, via_prev = reg.verify_machine_grace(mid, old_secret)
        self.assertIsNotNone(rec)
        self.assertTrue(via_prev)
        # verify_machine (chat) chi chap nhan secret moi.
        self.assertIsNotNone(reg.verify_machine(mid, new_secret))
        self.assertIsNone(reg.verify_machine(mid, old_secret))
        # Hoan tat xoay -> secret cu chet han.
        self.assertTrue(reg.get(mid)["rotation_required"])
        reg.complete_rotation(mid)
        self.assertFalse(reg.get(mid)["rotation_required"])
        rec, _ = reg.verify_machine_grace(mid, old_secret)
        self.assertIsNone(rec)

    def test_rotate_self_wrong_credential(self):
        client, _ = _client()
        _login(client)
        mid, _secret = _enroll_machine(client)
        r = client.post("/api/machine/rotate-secret", headers={
            "Authorization": f"Bearer {mid}.sai"}, json={})
        self.assertEqual(r.status_code, 401)


class TestMachineUpgradeRequiresConfirm(unittest.TestCase):
    def test_upgrade_without_confirm_rejected(self):
        client, _ = _client()
        _login(client)
        mid, _ = _enroll_machine(client)
        r = client.post(f"/api/machines/{mid}/upgrade", json={})
        self.assertEqual(r.status_code, 400)
        self.assertIn("confirm", r.text)


if __name__ == "__main__":
    unittest.main()
