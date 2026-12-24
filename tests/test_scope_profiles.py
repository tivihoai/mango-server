"""Test Server 1.3.3 — duyệt máy gán scope profile (Full mặc định).

- toolgroups: FULL_SCOPE = toàn bộ ALL_TOOLS (100, có powershell),
  RESTRICTED_SCOPE = 70 tool thu hẹp cũ (không powershell).
- Registry.set_status(approved): mặc định full, chọn restricted,
  profile lạ -> ValueError và máy giữ nguyên pending; public() có
  scope_profile; đặt scope tay -> profile "custom".
- Dashboard API approve: body tùy chọn {scope_profile}, không gửi =
  full, profile lạ = 400, audit ghi profile + số tool.
- Máy pending vẫn không gọi được tool (dashboard machine_call 403).
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))

from starlette.testclient import TestClient

from mangoserver import toolgroups
from mangoserver.app import build_app
from mangoserver.registry import Registry
from mangoserver.store import JsonStore


def _registry():
    tmp = tempfile.mkdtemp()
    return Registry(JsonStore(os.path.join(tmp, "registry.json"),
                              {"machines": {}}))


def _client():
    tmp = tempfile.mkdtemp()
    app = build_app(tmp)
    app.state.auth.set_admin_password("test-admin-password")
    client = TestClient(app)
    r = client.post("/api/login", json={"password": "test-admin-password"})
    assert r.status_code == 200, r.text
    client.headers["X-CSRF-Token"] = r.json().get("csrf_token", "")
    return client, app


class TestScopeProfiles(unittest.TestCase):
    def test_full_scope_is_all_tools(self):
        self.assertEqual(toolgroups.FULL_SCOPE,
                         sorted(toolgroups.ALL_TOOLS))
        self.assertEqual(len(toolgroups.FULL_SCOPE), 113)
        self.assertIn("powershell", toolgroups.FULL_SCOPE)
        self.assertIn("run_command", toolgroups.FULL_SCOPE)

    def test_restricted_scope_is_70(self):
        self.assertEqual(len(toolgroups.RESTRICTED_SCOPE), 70)
        self.assertEqual(len(set(toolgroups.RESTRICTED_SCOPE)), 70)
        self.assertTrue(set(toolgroups.RESTRICTED_SCOPE)
                        <= set(toolgroups.ALL_TOOLS))
        for dangerous in ("powershell", "run_command", "registry_set",
                          "user_add", "write_text_file", "delete_file"):
            self.assertNotIn(dangerous, toolgroups.RESTRICTED_SCOPE)

    def test_scope_for_profile(self):
        self.assertEqual(toolgroups.scope_for_profile(None),
                         toolgroups.FULL_SCOPE)
        self.assertEqual(toolgroups.scope_for_profile(""),
                         toolgroups.FULL_SCOPE)
        self.assertEqual(toolgroups.scope_for_profile("restricted"),
                         toolgroups.RESTRICTED_SCOPE)
        self.assertIsNone(toolgroups.scope_for_profile("la"))
        self.assertIsNone(toolgroups.scope_for_profile(123))
        # Bản sao: sửa kết quả không đụng hằng số.
        got = toolgroups.scope_for_profile("full")
        got.append("x")
        self.assertNotIn("x", toolgroups.FULL_SCOPE)


class TestRegistryApproveProfile(unittest.TestCase):
    def test_approve_default_full(self):
        reg = _registry()
        rec = reg.enroll("may-01", "2.2.3", "s", "mango_abc")
        self.assertIsNone(rec["scope_profile"])
        self.assertIsNone(rec["desired_scope"])
        self.assertTrue(reg.set_status("mango_abc", "approved",
                                       by="admin"))
        rec = reg.get("mango_abc")
        self.assertEqual(rec["scope_profile"], "full")
        self.assertEqual(rec["desired_scope"], toolgroups.FULL_SCOPE)
        self.assertIn("powershell", rec["desired_scope"])
        pub = reg.public(rec)
        self.assertEqual(pub["scope_profile"], "full")
        self.assertEqual(len(pub["desired_scope"]), 113)

    def test_approve_restricted(self):
        reg = _registry()
        reg.enroll("may-01", "2.2.3", "s", "mango_abc")
        self.assertTrue(reg.set_status("mango_abc", "approved",
                                       by="admin",
                                       scope_profile="restricted"))
        rec = reg.get("mango_abc")
        self.assertEqual(rec["scope_profile"], "restricted")
        self.assertEqual(rec["desired_scope"],
                         toolgroups.RESTRICTED_SCOPE)
        self.assertEqual(len(rec["desired_scope"]), 70)
        self.assertNotIn("powershell", rec["desired_scope"])

    def test_approve_invalid_profile_rejected(self):
        reg = _registry()
        reg.enroll("may-01", "2.2.3", "s", "mango_abc")
        with self.assertRaises(ValueError):
            reg.set_status("mango_abc", "approved",
                           scope_profile="full-het")
        rec = reg.get("mango_abc")
        self.assertEqual(rec["status"], "pending")
        self.assertIsNone(rec["scope_profile"])
        self.assertIsNone(rec["desired_scope"])

    def test_manual_scope_marks_custom(self):
        reg = _registry()
        reg.enroll("may-01", "2.2.3", "s", "mango_abc")
        reg.set_status("mango_abc", "approved")
        self.assertTrue(reg.set_desired_scope("mango_abc",
                                              ["mango_status"]))
        rec = reg.get("mango_abc")
        self.assertEqual(rec["scope_profile"], "custom")
        self.assertEqual(rec["desired_scope"], ["mango_status"])


class TestDashboardApproveProfile(unittest.TestCase):
    def _pending(self, app, machine_id="mango_test1"):
        app.state.registry.enroll("may-01", "2.2.3", "secret-1",
                                  machine_id)
        return machine_id

    def test_approve_no_body_defaults_full(self):
        client, app = _client()
        mid = self._pending(app)
        r = client.post(f"/api/machines/{mid}/approve", json={})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["scope_profile"], "full")
        self.assertEqual(body["scope_count"], 113)
        self.assertFalse(body["sent_to_machine"])  # máy offline
        machine = body["machine"]
        self.assertEqual(machine["status"], "approved")
        self.assertEqual(machine["scope_profile"], "full")
        self.assertIn("powershell", machine["desired_scope"])
        # Audit ghi profile + số tool.
        entries = [e for e in app.state.audit.read_last(50)
                   if e.get("event") == "dashboard.machine_approve"]
        self.assertTrue(entries)
        self.assertEqual(entries[0]["scope_profile"], "full")
        self.assertEqual(entries[0]["scope_count"], 113)

    def test_approve_restricted_choice(self):
        client, app = _client()
        mid = self._pending(app)
        r = client.post(f"/api/machines/{mid}/approve",
                        json={"scope_profile": "restricted"})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["scope_profile"], "restricted")
        self.assertEqual(body["scope_count"], 70)
        self.assertNotIn("powershell",
                         body["machine"]["desired_scope"])

    def test_approve_invalid_profile_400_stays_pending(self):
        client, app = _client()
        mid = self._pending(app)
        for bad in ("full-het", 123, ["full"]):
            r = client.post(f"/api/machines/{mid}/approve",
                            json={"scope_profile": bad})
            self.assertEqual(r.status_code, 400, f"profile={bad!r}")
            rec = app.state.registry.get(mid)
            self.assertEqual(rec["status"], "pending")
            self.assertIsNone(rec["desired_scope"])

    def test_approve_online_machine_gets_apply_scope(self):
        import json as _json
        client, app = _client()
        mid = self._pending(app)
        with client.websocket_connect("/ws") as ws:
            ws.send_text(_json.dumps(
                {"type": "auth", "machine_id": mid,
                 "secret": "secret-1"}))
            self.assertEqual(_json.loads(ws.receive_text())["type"],
                             "welcome")
            r = client.post(f"/api/machines/{mid}/approve",
                            json={"scope_profile": "restricted"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertTrue(r.json()["sent_to_machine"])
            msg = _json.loads(ws.receive_text())
            self.assertEqual(msg["type"], "admin")
            self.assertEqual(msg["action"], "apply_scope")
            self.assertEqual(msg["scope"],
                             toolgroups.RESTRICTED_SCOPE)

    def test_pending_cannot_call_tool(self):
        client, app = _client()
        mid = self._pending(app)
        r = client.post(f"/api/machines/{mid}/call",
                        json={"tool": "powershell",
                              "args": {"command": "whoami"}})
        self.assertEqual(r.status_code, 403)


if __name__ == "__main__":
    unittest.main()


class TestServerSideScopeEnforcement(unittest.TestCase):
    """desired_scope duoc Server enforce tren machine_call (MCP +
    dashboard), khong chi trong vao client tu ap dung scope."""

    def test_restricted_machine_powershell_denied_by_server(self):
        client, app = _client()
        _rec, token = app.state.auth.create_agent_token(
            "agent-test", ["*"], ["read", "control", "files", "admin"])
        rec = app.state.registry.enroll(
            name="may-restricted", version="0.14.2",
            secret="secret-1", machine_id="mango_restricted1")
        app.state.registry.set_status(
            "mango_restricted1", "approved", scope_profile="restricted")

        def mcp_call(tool):
            r = client.post("/mcp", json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "machine_call", "arguments": {
                    "machine_id": "mango_restricted1", "tool": tool,
                    "args": {}}}},
                headers={"Authorization": "Bearer " + token})
            self.assertEqual(r.status_code, 200, r.text)
            return r.json()["result"]

        # Tool ngoai scope: bi chan ngay o Server (truoc ca kiem tra
        # online), du client co bao cao tool do hay khong.
        res = mcp_call("powershell")
        self.assertTrue(res["isError"])
        self.assertIn("TOOL_NOT_IN_SCOPE", res["content"][0]["text"])
        # Tool trong scope: qua duoc cong scope (may offline nen loi
        # tiep theo la MACHINE_OFFLINE, khong phai scope).
        res = mcp_call("mango_status")
        self.assertTrue(res["isError"])
        self.assertIn("MACHINE_OFFLINE", res["content"][0]["text"])
        # Duong dashboard cung enforce.
        r = client.post("/api/machines/mango_restricted1/call",
                        json={"tool": "powershell", "args": {}})
        self.assertEqual(r.status_code, 403)
        self.assertIn("TOOL_NOT_IN_SCOPE", r.text)
