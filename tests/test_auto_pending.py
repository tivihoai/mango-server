"""Test ws.auto_pending (1.3.0, port từ live 1.2.3).

Máy trình đúng mã máy hợp lệ (mango_ + 12 hex) nhưng Server không có
bản ghi (registry bị mất như vụ 04-12) thì Server tự tạo bản ghi PENDING
thay vì từ chối — quản trị viên duyệt trên dashboard thì máy trở lại
đúng mã cũ. Không áp dụng khi đã có bản ghi (tránh cướp mã máy),
secret rỗng, sai định dạng mã máy, hoặc đã đủ số máy chờ duyệt tối đa.
"""
import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import unittest

import httpx
import websockets

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))

from mangoserver.app import build_app

PORT = 18781
BASE = f"http://127.0.0.1:{PORT}"


async def _ws_auth_once(machine_id, secret):
    """Nối WS, gửi auth, trả (thông điệp đầu tiên, còn mở hay không)."""
    try:
        async with websockets.connect(f"ws://127.0.0.1:{PORT}/ws",
                                      max_size=1024 * 1024) as ws:
            await ws.send(json.dumps(
                {"type": "auth", "machine_id": machine_id,
                 "secret": secret}))
            raw = await asyncio.wait_for(ws.recv(), timeout=10)
            msg = json.loads(raw)
            if msg.get("type") == "error":
                # Server gửi lỗi rồi đóng (4401) — xác nhận bằng recv tiếp.
                try:
                    await asyncio.wait_for(ws.recv(), timeout=5)
                except Exception:
                    pass
                return msg, False
            return msg, True
    except Exception as exc:  # noqa: BLE001 - nối thất bại cũng là kết quả
        return {"type": "exception", "error": str(exc)}, False


class TestAutoPending(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.app = build_app(cls.tmp)
        cls.app.state.auth.set_admin_password("test-admin-password")
        _, cls.boss_token = cls.app.state.auth.create_agent_token(
            "Admin", ["*"], ["read", "control", "files", "admin"])
        import uvicorn
        config = uvicorn.Config(cls.app, host="127.0.0.1", port=PORT,
                                log_level="error")
        cls.server = uvicorn.Server(config)
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                r = httpx.get(f"{BASE}/health", timeout=2, trust_env=False)
                if r.status_code == 200:
                    return
            except Exception:
                time.sleep(0.3)
        raise RuntimeError("Server khong khoi dong duoc")

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(timeout=10)

    def _login(self):
        c = httpx.Client(base_url=BASE, timeout=10, trust_env=False)
        r = c.post("/api/login", json={"password": "test-admin-password"})
        self.assertEqual(r.status_code, 200)
        c.headers["X-CSRF-Token"] = r.json().get("csrf_token", "")
        return c

    def _enroll_pending(self, name):
        """Enroll 1 máy qua mã đăng ký, trả (machine_id, secret)."""
        http = self._login()
        r = http.post("/api/enrollment", json={"label": name})
        self.assertEqual(r.status_code, 200)
        r = httpx.post(f"{BASE}/api/enroll", trust_env=False, json={
            "enrollment_token": r.json()["token"], "machine_name": name},
            timeout=10)
        self.assertEqual(r.status_code, 200)
        return r.json()["machine_id"], r.json()["secret"]

    def test_auto_pending_respects_max_pending(self):
        # Chạy đầu tiên theo thứ tự ABC: đặt giới hạn 1 máy chờ duyệt,
        # enroll 1 máy pending rồi nối máy lạ -> bị từ chối. Dọn dẹp
        # cuối test để không ảnh hưởng test khác.
        self.app.state.auth.set_max_pending_machines(1)
        mid, _secret = self._enroll_pending("PC-gioi-han")
        try:
            self.assertEqual(self.app.state.registry.pending_count(), 1)
            msg, is_open = asyncio.run(_ws_auth_once(
                "mango_abcdef123456", "secret-may-la"))
            self.assertFalse(is_open)
            self.assertEqual(msg.get("type"), "error")
            self.assertIsNone(self.app.state.registry.get("mango_abcdef123456"))
        finally:
            self.app.state.registry.delete(mid)
            self.app.state.auth.set_max_pending_machines(20)

    def test_known_machine_wrong_secret_rejected(self):
        mid, secret = self._enroll_pending("PC-that")
        try:
            msg, is_open = asyncio.run(_ws_auth_once(mid, "secret-sai"))
            self.assertFalse(is_open)
            self.assertEqual(msg.get("type"), "error")
            self.assertIn("BAD_MACHINE_CREDENTIAL", msg.get("error", ""))
            # Không tạo bản ghi trùng, máy gốc vẫn còn nguyên.
            self.assertEqual(len(self.app.state.registry.list_public()), 1)
            self.assertEqual(self.app.state.registry.get(mid)["status"],
                             "pending")
        finally:
            self.app.state.registry.delete(mid)

    def test_unknown_machine_auto_pending(self):
        mid = "mango_abcdef123456"
        msg, is_open = asyncio.run(_ws_auth_once(mid, "secret-may-cu"))
        self.assertTrue(is_open, msg)
        self.assertEqual(msg.get("type"), "welcome")
        self.assertEqual(msg.get("status"), "pending")
        rec = self.app.state.registry.get(mid)
        self.assertIsNotNone(rec)
        self.assertEqual(rec["status"], "pending")
        self.assertGreaterEqual(rec["reg_no"], 1)
        # Audit có ghi ws.auto_pending.
        entries = self.app.state.audit.read_last(50)
        self.assertTrue(any(
            e.get("event") == "ws.auto_pending"
            and e.get("machine_id") == mid for e in entries))
        # Máy xuất hiện trong machine_list (qua MCP) ở trạng thái pending.
        r = httpx.post(f"{BASE}/mcp", trust_env=False, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "machine_list", "arguments": {}}},
            headers={"Authorization": f"Bearer {self.boss_token}"},
            timeout=30)
        self.assertEqual(r.status_code, 200)
        out = json.loads(r.json()["result"]["content"][0]["text"])
        found = [m for m in out["machines"] if m["machine_id"] == mid]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["status"], "pending")

    def test_unknown_machine_bad_id_format_rejected(self):
        msg, is_open = asyncio.run(_ws_auth_once("may-lung-tung", "secret-x"))
        self.assertFalse(is_open)
        self.assertEqual(msg.get("type"), "error")
        self.assertIsNone(self.app.state.registry.get("may-lung-tung"))

    def test_unknown_machine_empty_secret_rejected(self):
        msg, is_open = asyncio.run(_ws_auth_once("mango_123456abcdef", ""))
        self.assertFalse(is_open)
        self.assertEqual(msg.get("type"), "error")
        self.assertIsNone(self.app.state.registry.get("mango_123456abcdef"))


if __name__ == "__main__":
    unittest.main()
