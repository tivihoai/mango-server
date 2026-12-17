#!/usr/bin/env python3
"""Unit test cho co che tu sua loi cua client macOS 2.2.2 (chi dung
stdlib + websockets cho ServerLink).

Port tu tests/test_selfheal.py cua Windows (MangoMCP 0.15.0, 18 test),
dieu chinh cho Mac: sys.path tro ve client-mac, ClientConfig cua Mac,
them test ServerLink (watchdog/heartbeat, timeout goi local, dispatch
nen, khoi dong lai engine local).

Chay (can websockets — cai trong venv rieng, khong can macOS that):
    /tmp/mango-venv/bin/python tests/test_selfheal_mac.py
    # hoac: python3 tests/test_selfheal_mac.py (neu da co websockets)
Test tich hop tren may Mac that (mock WS im lang, fallback) chua co —
giong ban Windows, nam trong test plan o README-macOS.md.
"""
import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLIENT_MAC_DIR = HERE.parent
sys.path.insert(0, str(CLIENT_MAC_DIR))

from mangoclient.selfheal import (DEFAULTS, HeartbeatFile, Watchdog,
                                  default_heartbeat_path, load_settings)


def _make_config(tmpdir, **overrides):
    """ClientConfig Mac tam (ghi file that trong tmpdir)."""
    from mangoclient.config import ClientConfig
    cfg_path = Path(tmpdir) / "server-client.json"
    data = {"server_host": "127.0.0.1", "server_port": 18799,
            "use_tls": False, "machine_id": "mac-test",
            "machine_secret": "",
            "server_allowed_tools": ["system_info", "mango_status"]}
    data.update(overrides)
    cfg_path.write_text(json.dumps(data), encoding="utf-8")
    return ClientConfig(str(cfg_path))


class TestLoadSettings(unittest.TestCase):
    def test_defaults(self):
        s = load_settings({})
        self.assertEqual(s, DEFAULTS)
        self.assertEqual(s["no_ack_seconds"], 90)
        self.assertEqual(s["check_seconds"], 5)
        self.assertEqual(s["max_failures_before_fallback"], 3)
        self.assertEqual(s["max_failures_before_escalate"], 5)
        self.assertEqual(s["fallback_urls"], [])
        self.assertEqual(s["heartbeat_stale_seconds"], 60)
        self.assertEqual(s["server_stale_escalate_seconds"], 600)

    def test_override(self):
        s = load_settings({"selfheal": {"no_ack_seconds": 15,
                                         "check_seconds": 2,
                                         "max_failures_before_fallback": 2}})
        self.assertEqual(s["no_ack_seconds"], 15)
        self.assertEqual(s["check_seconds"], 2)
        self.assertEqual(s["max_failures_before_fallback"], 2)
        self.assertEqual(s["max_failures_before_escalate"], 5)  # giu mac dinh

    def test_top_level_fallback_urls(self):
        s = load_settings({"server_fallback_urls": ["ws://127.0.0.1:18798/ws"]})
        self.assertEqual(s["fallback_urls"], ["ws://127.0.0.1:18798/ws"])

    def test_bad_types_fall_back_to_default(self):
        s = load_settings({"selfheal": {"no_ack_seconds": "khong-phai-so",
                                         "check_seconds": None,
                                         "fallback_urls": "khong-phai-list"}})
        self.assertEqual(s["no_ack_seconds"], 90)
        self.assertEqual(s["check_seconds"], 5)
        self.assertEqual(s["fallback_urls"], [])

    def test_no_ack_minimum_10s(self):
        s = load_settings({"selfheal": {"no_ack_seconds": 1}})
        self.assertEqual(s["no_ack_seconds"], 10)

    def test_non_dict_input(self):
        self.assertEqual(load_settings(None), DEFAULTS)
        self.assertEqual(load_settings("chuoi"), DEFAULTS)


class TestWatchdog(unittest.TestCase):
    def test_fresh_no_reconnect(self):
        wd = Watchdog(90)
        self.assertFalse(wd.needs_reconnect())
        self.assertLess(wd.seconds_since_message(), 1.0)

    def test_timeout_triggers_once(self):
        wd = Watchdog(0.05)
        time.sleep(0.07)
        self.assertTrue(wd.needs_reconnect())
        wd.mark_forced()
        self.assertFalse(wd.needs_reconnect())  # chi ep 1 lan/ket noi

    def test_note_message_resets(self):
        wd = Watchdog(0.05)
        time.sleep(0.07)
        self.assertTrue(wd.needs_reconnect())
        wd.note_message()
        self.assertFalse(wd.needs_reconnect())
        self.assertLess(wd.seconds_since_message(), 1.0)

    def test_reset_for_new_connection(self):
        wd = Watchdog(0.05)
        time.sleep(0.07)
        wd.mark_forced()
        wd.reset_for_new_connection()
        self.assertFalse(wd.needs_reconnect())


class TestHeartbeatFile(unittest.TestCase):
    def test_write_read_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p = str(Path(d) / "hb.json")
            hb = HeartbeatFile(p)
            hb.write("connected", server_ts=1234567.0, fail_count=2,
                     url="wss://example:8443/ws")
            data = HeartbeatFile.read(p)
            self.assertEqual(data["state"], "connected")
            self.assertEqual(data["server_ts"], 1234567.0)
            self.assertEqual(data["fail_count"], 2)
            self.assertEqual(data["url"], "wss://example:8443/ws")
            self.assertEqual(data["pid"], os.getpid())
            self.assertGreater(data["loop_ts"], 0)

    def test_read_missing_returns_none(self):
        self.assertIsNone(HeartbeatFile.read("/khong/toan/tai/hb.json"))

    def test_read_corrupt_returns_none(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "hb.json"
            p.write_text("{khong phai json", encoding="utf-8")
            self.assertIsNone(HeartbeatFile.read(str(p)))

    def test_stale_classification(self):
        now = time.time()
        fresh = {"loop_ts": now - 5, "server_ts": now - 5}
        self.assertLess(HeartbeatFile.loop_stale_seconds(fresh, now), 60)
        self.assertLess(HeartbeatFile.server_stale_seconds(fresh, now), 600)
        stale_loop = {"loop_ts": now - 120, "server_ts": now - 120}
        self.assertGreater(HeartbeatFile.loop_stale_seconds(stale_loop, now), 60)
        # loop moi nhung server cu: dung truong hop client khong noi duoc Server
        stale_server = {"loop_ts": now - 5, "server_ts": now - 900}
        self.assertLess(HeartbeatFile.loop_stale_seconds(stale_server, now), 60)
        self.assertGreater(HeartbeatFile.server_stale_seconds(stale_server, now), 600)
        self.assertIsNone(HeartbeatFile.loop_stale_seconds(None, now))
        self.assertIsNone(HeartbeatFile.loop_stale_seconds({}, now))

    def test_write_never_raises(self):
        hb = HeartbeatFile("/thu-muc-khong-ghi-duoc/hb.json")
        hb.write("connected", server_ts=0)  # khong duoc nem exception

    def test_default_path_next_to_config(self):
        p = default_heartbeat_path("/tmp/xyz/server-client.json")
        # So sanh dang Path de chay duoc ca tren Windows (C:\tmp\...)
        # lan POSIX (/tmp/...); y nghia test khong doi.
        self.assertEqual(Path(p).resolve(),
                         Path("/tmp/xyz/client-heartbeat.json").resolve())


class TestUrlCandidates(unittest.TestCase):
    def test_candidates_primary_plus_fallback(self):
        from mangoclient.config import ClientConfig
        with tempfile.TemporaryDirectory() as d:
            cfg_path = Path(d) / "server-client.json"
            cfg_path.write_text(json.dumps({
                "server_host": "127.0.0.1", "server_port": 18799,
                "use_tls": False,
                "server_fallback_urls": ["ws://127.0.0.1:18798/ws",
                                         "ws://127.0.0.1:18798/ws",
                                         "khong-phai-url"]}),
                encoding="utf-8")
            cfg = ClientConfig(str(cfg_path))
            urls = cfg.ws_url_candidates()
            self.assertEqual(urls, ["ws://127.0.0.1:18799/ws",
                                    "ws://127.0.0.1:18798/ws"])

    def test_no_fallback_by_default(self):
        # Mac dinh Mac: khong co server du phong (quyet dinh cua sep Jun).
        from mangoclient.config import ClientConfig
        with tempfile.TemporaryDirectory() as d:
            cfg_path = Path(d) / "server-client.json"
            cfg_path.write_text(json.dumps({
                "server_host": "example.local", "server_port": 8443,
                "use_tls": True}), encoding="utf-8")
            cfg = ClientConfig(str(cfg_path))
            self.assertEqual(cfg.ws_url_candidates(),
                             ["wss://example.local:8443/ws"])
            self.assertEqual(cfg.data.get("server_fallback_urls"), [])


class FakeLocal:
    """Engine local gia: giong DirectEngine (call_tool + initialize)."""

    def __init__(self, behavior="ok", delay=0.0, slow_tools=None):
        self.behavior = behavior
        self.delay = delay
        # Chi cac tool trong slow_tools moi cham (None = tat ca cham).
        self.slow_tools = slow_tools
        self.init_calls = 0
        self.calls = []

    def initialize(self):
        self.init_calls += 1
        return True

    def call_tool(self, name, args):
        self.calls.append(name)
        if self.delay and (self.slow_tools is None
                           or name in self.slow_tools):
            time.sleep(self.delay)
        if self.behavior == "raise":
            raise RuntimeError("local boom")
        return {"content": [{"text": json.dumps({"ok": True})}]}


class FakeWS:
    """WebSocket gia: chi ghi lai message da gui."""

    def __init__(self):
        self.sent = []
        self.closed = False

    async def send(self, msg):
        self.sent.append(json.loads(msg))

    async def close(self):
        self.closed = True


class TestMacServerLink(unittest.IsolatedAsyncioTestCase):
    async def test_defaults_wired(self):
        from mangoclient.agent import ServerLink
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d)
            link = ServerLink(cfg, FakeLocal())
            self.assertEqual(link._sh["no_ack_seconds"], 90)
            self.assertEqual(link._sh["check_seconds"], 5)
            self.assertEqual(link._state, "starting")
            self.assertEqual(link._fail_count, 0)
            self.assertEqual(link._local_fail_count, 0)
            self.assertEqual(link._url_index, 0)
            # File heartbeat mac dinh nam canh file config.
            self.assertTrue(str(link._hb.path).endswith("client-heartbeat.json"))
            # Windows: tempfile tra casing `Temp` con TEMP env la `TEMP`;
            # so sanh khong phan biet hoa/thuong va dau phan cach.
            self.assertEqual(
                str(link._hb.path.parent).lower().replace("\\", "/"),
                str(Path(cfg.path).parent).lower().replace("\\", "/"))

    async def test_execute_call_timeout(self):
        from mangoclient.agent import ServerLink
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d)
            link = ServerLink(cfg, FakeLocal(delay=0.3), call_timeout=0.1)
            ok, result = await link.execute_call("system_info", {})
            self.assertFalse(ok)
            self.assertEqual(result["error"], "LOCAL_CALL_TIMEOUT")
            self.assertEqual(link._local_fail_count, 1)

    async def test_three_local_failures_reinit_engine(self):
        from mangoclient.agent import ServerLink
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d)
            local = FakeLocal(behavior="raise")
            link = ServerLink(cfg, local)
            for _ in range(3):
                ok, result = await link.execute_call("system_info", {})
                self.assertFalse(ok)
                self.assertEqual(result["error"], "LOCAL_MCP_ERROR")
            # Sau 3 loi lien tiep: thu khoi dong lai engine local 1 lan,
            # dem reset ve 0 (DirectEngine.initialize() la no-op).
            self.assertEqual(local.init_calls, 1)
            self.assertEqual(link._local_fail_count, 0)
            ok, _result = await link.execute_call("system_info", {})
            self.assertFalse(ok)
            self.assertEqual(link._local_fail_count, 1)

    async def test_handle_call_message_sends_result(self):
        from mangoclient.agent import ServerLink
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d)
            link = ServerLink(cfg, FakeLocal())
            ws = FakeWS()
            await link._handle_call_message(ws, {
                "type": "call", "call_id": "c1",
                "tool": "system_info", "args": {}})
            self.assertEqual(len(ws.sent), 1)
            self.assertEqual(ws.sent[0]["type"], "result")
            self.assertEqual(ws.sent[0]["call_id"], "c1")
            self.assertTrue(ws.sent[0]["ok"])

    async def test_background_dispatch_does_not_block(self):
        """1 tool cham (0.3s) chay nen khong chan message khac: tao tac
        vu cho call cham, goi ngay call nhanh — call nhanh xong truoc
        khi tac vu cham ket thuc."""
        from mangoclient.agent import ServerLink
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d)
            link = ServerLink(cfg, FakeLocal(delay=0.3,
                                            slow_tools={"system_info"}))
            ws = FakeWS()
            slow = asyncio.create_task(link._handle_call_message(ws, {
                "type": "call", "call_id": "slow",
                "tool": "system_info", "args": {}}))
            await asyncio.sleep(0.05)
            self.assertFalse(slow.done())  # call cham van dang chay
            await link._handle_call_message(ws, {
                "type": "call", "call_id": "fast",
                "tool": "mango_status", "args": {}})
            # Call nhanh da gui ket qua trong khi call cham chua xong.
            self.assertEqual([m["call_id"] for m in ws.sent], ["fast"])
            await slow
            self.assertEqual([m["call_id"] for m in ws.sent],
                             ["fast", "slow"])


class TestVersion(unittest.TestCase):
    def test_version_is_2_2_3(self):
        from mangoclient import VERSION
        self.assertEqual(VERSION, "2.3.0")
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d)
            self.assertEqual(cfg.client_version, "2.3.0")


if __name__ == "__main__":
    unittest.main(verbosity=2)
