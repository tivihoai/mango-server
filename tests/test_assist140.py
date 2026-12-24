"""Test Assist 1.4.0/2.3.0: parser, safety gate, mode, batch,
frame-diff stream, latency, scope profile, server latency API logic.
Chay tren Linux, mock phan tu/capture — khong can may that."""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
sys.path.insert(0, os.path.join(ROOT, "client-2.0", "client"))

from mangoengine import assist  # noqa: E402
from mangoengine.errors import MangoError  # noqa: E402


class FakeConfig:
    def permission(self, group):
        return True


CFG = FakeConfig()
EL = {"name": "Save", "role": "ButtonControl", "rect": [10, 10, 80, 30],
      "center": [50, 25], "enabled": True, "is_password": False,
      "automation_id": "", "window_title": "", "matches": 1}


class AssistBase(unittest.TestCase):
    def setUp(self):
        assist._state.update({"mode": "drive", "stopped": False,
                              "stop_reason": "", "marker": None,
                              "pending": {}, "streams": {},
                              "latency": []})


class TestParser(AssistBase):
    def test_commands_en_vi(self):
        self.assertEqual(assist.parse_instant("scroll down 5"),
                         {"action": "scroll", "direction": "down",
                          "amount": 5})
        self.assertEqual(assist.parse_instant("cuộn lên")["direction"],
                         "up")
        self.assertEqual(assist.parse_instant("tab"),
                         {"action": "press", "key": "tab"})
        self.assertEqual(assist.parse_instant("press enter")["key"],
                         "enter")
        self.assertEqual(assist.parse_instant("click Save"),
                         {"action": "click", "name": "Save"})
        self.assertEqual(assist.parse_instant("bấm Lưu")["name"], "Lưu")
        got = assist.parse_instant("type hello into Name")
        self.assertEqual((got["text"], got["name"]), ("hello", "Name"))
        self.assertEqual(assist.parse_instant("open Notepad")["app"],
                         "Notepad")
        self.assertEqual(assist.parse_instant("mở Notepad")["action"],
                         "open")
        self.assertEqual(assist.parse_instant("wait 2s")["ms"], 2000)

    def test_parse_fail(self):
        with self.assertRaises(MangoError) as cm:
            assist.parse_instant("do something vague please")
        self.assertEqual(cm.exception.code, "INSTANT_PARSE_FAILED")


class TestSafetyGate(AssistBase):
    def test_risk_detection(self):
        self.assertIn("send", assist.risk_of({"name": "Send email"}))
        self.assertIn("delete", assist.risk_of({"name": "Xóa file"}))
        self.assertIn("pay", assist.risk_of({"name": "Thanh toán"}))
        self.assertIn("credential",
                      assist.risk_of({"name": "Password",
                                      "is_password": True}))
        self.assertEqual(assist.risk_of({"name": "Save"}), [])

    def test_gate_two_step(self):
        with mock.patch.object(assist, "resolve_element",
                               return_value=dict(EL, name="Send")), \
             mock.patch.object(assist, "_background_act",
                               return_value={"ok": True,
                                             "method": "mock"}) as act:
            out = assist.background_action(CFG, action="click",
                                           name="Send")
            self.assertTrue(out["confirmation_required"])
            act.assert_not_called()
            done = assist.assist_confirm(
                CFG, confirmation_token=out["confirmation_token"])
            self.assertTrue(done["ok"])
            act.assert_called_once()
            with self.assertRaises(MangoError):
                assist.assist_confirm(
                    CFG, confirmation_token=out["confirmation_token"])


class TestModes(AssistBase):
    def test_guide_blocks_legacy(self):
        assist.assist_mode_set(CFG, mode="guide")
        with self.assertRaises(MangoError) as cm:
            assist.enforce_legacy("mouse_click")
        self.assertEqual(cm.exception.code, "MODE_ENFORCED")
        assist.enforce_legacy("guide_marker")  # khong raise
        assist.enforce_legacy("screenshot")

    def test_background_blocks_pointer(self):
        assist.assist_mode_set(CFG, mode="background")
        with self.assertRaises(MangoError):
            assist.enforce_legacy("keyboard_type")
        assist.enforce_legacy("background_action")

    def test_stop_latches(self):
        assist.assist_stop(CFG, reason="test")
        with self.assertRaises(MangoError) as cm:
            assist.enforce_legacy("mouse_click")
        self.assertEqual(cm.exception.code, "ASSIST_STOPPED")
        assist.assist_mode_set(CFG, mode="drive")
        assist.enforce_legacy("mouse_click")

    def test_guide_never_acts(self):
        with mock.patch.object(assist, "resolve_element",
                               return_value=dict(EL)), \
             mock.patch.object(assist, "_show_marker",
                               return_value={"rendered": True}):
            out = assist.guide_marker(CFG, name="Save")
            self.assertFalse(out["acted"])
            self.assertEqual(out["marker"]["shape"], "circle")

    def test_dry_run_never_acts(self):
        with mock.patch.object(assist, "resolve_element",
                               return_value=dict(EL)), \
             mock.patch.object(assist, "_show_marker",
                               return_value={"rendered": True}), \
             mock.patch.object(assist, "_background_act") as act:
            out = assist.dry_run_action(CFG, action="click", name="Save")
            self.assertFalse(out["acted"])
            self.assertTrue(out["dry_run"])
            act.assert_not_called()


class TestBatch(AssistBase):
    def test_batch_sequential_and_stop_on_error(self):
        with mock.patch.object(assist, "_execute_action",
                               side_effect=[{"ok": True},
                                            MangoError("X", "boom"),
                                            {"ok": True}]) as ex:
            out = assist.command_batch(
                CFG, lines=["click A", "click B", "click C"])
            self.assertFalse(out["ok"])
            self.assertEqual(out["stopped_at"], 2)
            self.assertEqual(ex.call_count, 2)

    def test_batch_recheck_moved(self):
        moved = dict(EL, center=[500, 25], rect=[460, 10, 80, 30])
        with mock.patch.object(assist, "resolve_element",
                               return_value=moved):
            with self.assertRaises(MangoError) as cm:
                assist._recheck_ref({"name": "Save",
                                     "rect": [10, 10, 80, 30]}, moved)
            self.assertEqual(cm.exception.code, "ELEMENT_MOVED")

    def test_batch_tool_allowlist(self):
        out = assist.command_batch(
            CFG, steps=[{"tool": "powershell",
                         "args": {"command": "echo hi"}}])
        self.assertFalse(out["ok"])
        self.assertEqual(out["reason"], "BATCH_TOOL_DENIED")


class TestStream(AssistBase):
    def _frame(self, w=128, h=128, val=10):
        return w, h, bytes([val, val, val, 255]) * (w * h), None

    def test_change_gated_and_mask(self):
        assist.screen_stream_start(CFG, stream_id="s1",
                                   min_interval_ms=0, max_width=128)
        with mock.patch.object(assist, "_capture_rgba",
                               return_value=self._frame()), \
             mock.patch.object(assist, "_password_rects",
                               return_value=[[0, 0, 10, 10]]):
            first = assist.screen_stream_poll(CFG, stream_id="s1")
            self.assertTrue(first["changed"])
            self.assertEqual(first["masked_password_fields"], 1)
            self.assertIn("image_base64", first)
            second = assist.screen_stream_poll(CFG, stream_id="s1")
            self.assertFalse(second["changed"])
            self.assertIsNone(second["image"])
            self.assertEqual(second["frames_suppressed"], 1)
        with mock.patch.object(assist, "_capture_rgba",
                               return_value=self._frame(val=99)), \
             mock.patch.object(assist, "_password_rects",
                               return_value=[]):
            third = assist.screen_stream_poll(CFG, stream_id="s1")
            self.assertTrue(third["changed"])
            self.assertTrue(third["changed_tiles"])
        stopped = assist.screen_stream_stop(CFG, stream_id="s1")
        self.assertTrue(stopped["existed"])

    def test_throttle_and_cap(self):
        assist.screen_stream_start(CFG, stream_id="s2",
                                   min_interval_ms=60000, max_width=128,
                                   max_bytes=16384)
        with mock.patch.object(assist, "_capture_rgba",
                               return_value=self._frame(512, 512)), \
             mock.patch.object(assist, "_password_rects",
                               return_value=[]):
            first = assist.screen_stream_poll(CFG, stream_id="s2")
            self.assertLessEqual(first["image_bytes"], 16384)
            again = assist.screen_stream_poll(CFG, stream_id="s2")
            self.assertTrue(again["throttled"])


class TestLatency(AssistBase):
    def test_client_metrics(self):
        assist.record_latency("background_action",
                              {"observation_ms": 10, "inference_ms": 20,
                               "dispatch_ms": 1, "app_ms": 30,
                               "feedback_ms": 5})
        out = assist.latency_metrics(CFG)
        self.assertEqual(out["count"], 1)
        self.assertEqual(out["stages"]["app"]["avg_ms"], 30)
        self.assertEqual(out["stages"]["total"]["avg_ms"], 66)

    def test_server_latency_store(self):
        from mangoserver.latency import LatencyStore
        store = LatencyStore()
        store.record("m1", "background_action",
                     {"observation_ms": 5, "transport_ms": 40,
                      "total_ms": 45})
        summary = store.summary(machine_id="m1")
        self.assertEqual(summary["stages"]["transport"]["p50_ms"], 40)
        self.assertIn("background_action", summary["by_tool_total"])


class TestScopeProfiles(unittest.TestCase):
    def test_full_113_restricted_70(self):
        from mangoserver import toolgroups as tg
        self.assertEqual(len(tg.ALL_TOOLS), 113)
        self.assertEqual(len(tg.FULL_SCOPE), 113)
        self.assertEqual(len(tg.RESTRICTED_SCOPE), 70)
        for tool in ("assist_status", "guide_marker", "dry_run_action",
                     "screen_stream_start", "latency_metrics"):
            self.assertIn(tool, tg.RESTRICTED_SCOPE)
        for tool in ("background_action", "instant_command",
                     "command_batch", "assist_mode_set",
                     "assist_confirm", "powershell"):
            self.assertNotIn(tool, tg.RESTRICTED_SCOPE)
        self.assertEqual(tg.tool_group("assist_status"), "read")
        self.assertEqual(tg.tool_group("background_action"), "control")

    def test_versions(self):
        from mangoserver import VERSION as server_version
        self.assertEqual(server_version, "1.4.3")
        self.assertEqual(assist.ASSIST_VERSION, "2.3.3")


if __name__ == "__main__":
    unittest.main()
