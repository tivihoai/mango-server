"""Test Windows Client 2.3.3: overlay on-demand, khong thuong tru.

- bind khong spawn/pill; pulse (tool thuong) khong spawn.
- busy/notify/marker moi spawn; het/clear + grace thi stop.
- GUI agent cu lech version bi shutdown + mo lai (chong UNKNOWN_TOOL
  do agent cu song sot qua upgrade).
- Updater dong MangoOverlay truoc robocopy (khong khoa exe).
Chay tren Linux bang mock, khong can may Windows that.
"""
import json
import socket
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
sys.path.insert(0, os.path.join(ROOT, "client-2.0", "client"))

from mangoengine import assist, gui, ipc, overlay  # noqa: E402
from mangoclient import updater  # noqa: E402


class FakeProc:
    def __init__(self):
        self.alive = True
        self.terminated = False

    def poll(self):
        return None if self.alive else 0

    def terminate(self):
        self.terminated = True
        self.alive = False


class FakeConfig:
    def __init__(self, base):
        self.base_dir = str(base)

    def permission(self, group):
        return True


class OverlayBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        (base / "bin").mkdir()
        (base / "bin" / "MangoOverlay.exe").write_bytes(b"fake")
        self.cfg = FakeConfig(base)
        self.procs = []

        def fake_popen(*args, **kwargs):
            proc = FakeProc()
            self.procs.append(proc)
            return proc

        self._env = mock.patch.dict(
            os.environ, {"MANGO_OVERLAY_IDLE_GRACE_SECONDS": "0"})
        self._env.start()
        self._win = mock.patch.object(overlay.backend, "IS_WINDOWS", True)
        self._win.start()
        self._popen = mock.patch.object(
            overlay.subprocess, "Popen", side_effect=fake_popen)
        self._popen.start()
        self._comp = mock.patch.object(overlay, "_companions",
                                       return_value=[])
        self._comp.start()
        self._reset()
        overlay.bind(self.cfg)

    def _reset(self):
        if overlay._idle_timer is not None:
            overlay._idle_timer.cancel()
        overlay._state.update({"busy_until": 0, "message": "", "toast": "",
                               "toast_until": 0, "marker": None,
                               "visible": False, "shutdown": False})
        overlay._bound = False
        overlay._started = False
        overlay._proc = None
        overlay._suppressed = False

    def tearDown(self):
        self._reset()
        self._comp.stop()
        self._popen.stop()
        self._win.stop()
        self._env.stop()
        self.tmp.cleanup()

    def state_file(self):
        return json.loads(
            (Path(self.tmp.name) / "overlay_state.json").read_text(
                encoding="utf-8"))


class TestOnDemand(OverlayBase):
    def test_bind_does_not_spawn(self):
        self.assertEqual(self.procs, [])
        st = overlay.status()
        self.assertTrue(st["bound"])
        self.assertTrue(st["on_demand"])
        self.assertFalse(st["running"])
        self.assertFalse(st["started"])
        self.assertFalse(st["visible"])
        self.assertFalse(st["busy"])
        state = self.state_file()
        self.assertTrue(state["shutdown"])
        self.assertFalse(state["visible"])

    def test_pulse_does_not_spawn(self):
        overlay.pulse()
        overlay.pulse(10)
        self.assertEqual(self.procs, [])
        self.assertFalse(overlay.status()["busy"])

    def test_busy_spawns_then_stops_after_clear(self):
        out = overlay.set_busy(True, "dang lam")
        self.assertTrue(out["ok"])
        self.assertEqual(len(self.procs), 1)
        self.assertTrue(overlay.status()["visible"])
        self.assertTrue(overlay.status()["busy"])
        overlay.set_busy(False)
        time.sleep(0.3)
        self.assertTrue(self.procs[0].terminated)
        self.assertFalse(overlay.status()["running"])
        self.assertTrue(self.state_file()["shutdown"])

    def test_notify_spawns_then_expires(self):
        out = overlay.notify("xin chao", seconds=5)
        self.assertTrue(out["ok"])
        self.assertEqual(len(self.procs), 1)
        with overlay._lock:
            overlay._state["toast_until"] = int(time.time()) - 1
        overlay._schedule_idle_stop()
        time.sleep(0.3)
        self.assertTrue(self.procs[0].terminated)
        self.assertFalse(overlay.status()["running"])

    def test_marker_spawns_then_clear_stops(self):
        marker = {"x": 10, "y": 10, "until": int(time.time()) + 60,
                  "label": "Save"}
        out = overlay.set_marker(marker)
        self.assertTrue(out["rendered"])
        self.assertEqual(len(self.procs), 1)
        self.assertEqual(self.state_file()["marker"]["label"], "Save")
        overlay.set_marker(None)
        time.sleep(0.3)
        self.assertTrue(self.procs[0].terminated)
        self.assertFalse(overlay.status()["running"])

    def test_marker_expiry_stops(self):
        marker = {"x": 1, "y": 1, "until": int(time.time()) - 1}
        overlay.set_marker(marker)
        time.sleep(0.3)
        self.assertTrue(self.procs[0].terminated)

    def test_assist_show_marker_ensures_overlay(self):
        marker = {"x": 5, "y": 5, "until": int(time.time()) + 60,
                  "label": "Guide"}
        with mock.patch.object(assist, "_platform", return_value="windows"):
            out = assist._show_marker(self.cfg, marker)
        self.assertTrue(out["rendered"])
        self.assertEqual(len(self.procs), 1)
        with mock.patch.object(assist, "_platform", return_value="windows"):
            assist._clear_marker(self.cfg)
        time.sleep(0.3)
        self.assertTrue(self.procs[0].terminated)


    def test_assist_status_reports_overlay(self):
        with mock.patch.object(assist, "_platform", return_value="windows"):
            out = assist.assist_status(self.cfg)
        self.assertIsNotNone(out["overlay"])
        self.assertTrue(out["overlay"]["bound"])
        self.assertFalse(out["overlay"]["running"])

class TestGuiAgentVersion(unittest.TestCase):
    def test_stale_gui_agent_relaunched(self):
        cfg = mock.Mock()
        cfg.data = {}
        cfg.path = "C:\\MangoClient\\server-client.json"
        router = gui.GuiRouter.__new__(gui.GuiRouter)
        router.config = cfg
        router.host, router.port, router.login_timeout = "127.0.0.1", 18767, 5
        router._started = True
        router._start_lock = gui.threading.Lock()
        router._launch_info = None
        inner = mock.Mock()
        inner.is_connected.side_effect = [True, False]
        inner.agent_info.side_effect = [
            {"version": "2.3.0", "pid": 111},
            {"version": gui.EXPECTED_GUI_AGENT_VERSION, "pid": 222},
        ]
        inner.wait_for_agent.return_value = True
        router._router = inner
        with mock.patch.object(gui.session, "find_console_session",
                               return_value={"session_id": 1}), \
             mock.patch.object(gui.session, "gui_agent_command",
                               return_value=(["gui_agent.py"], "C:\\")), \
             mock.patch.object(gui.session, "launch_agent",
                               return_value={"pid": 222}) as launch:
            out = router.ensure_agent()
        inner.shutdown_agent.assert_called_once()
        launch.assert_called_once()
        self.assertTrue(out["launched"])
        self.assertEqual(out["agent"]["version"],
                         gui.EXPECTED_GUI_AGENT_VERSION)


class TestRouterVersionGuard(unittest.TestCase):
    def _hello(self, router, version, pid):
        server, client = socket.socketpair()
        client.sendall((json.dumps(
            {"type": "hello", "pid": pid, "session_id": 1,
             "username": "u", "version": version}) + "\n").encode())
        router._register_connection(server)
        return client

    def test_stale_hello_gets_shutdown_and_does_not_replace(self):
        router = ipc.ControlRouter("127.0.0.1", 0,
                                   expected_version="2.3.3")
        good = self._hello(router, "2.3.3", 222)
        self.assertEqual(router.agent_info()["pid"], 222)
        stale = self._hello(router, "2.3.0", 111)
        stale.settimeout(2)
        line = stale.makefile("rb").readline()
        self.assertEqual(json.loads(line.decode())["tool"], "__shutdown")
        self.assertEqual(router.agent_info()["pid"], 222)
        good.close(); stale.close(); router.stop()


class TestUpdaterAndSources(unittest.TestCase):
    def test_updater_kills_overlay_before_robocopy(self):
        _name, content = updater.render_update_script(
            "C:\\staging", "C:\\MangoClient", "", False, 123, windows=True)
        self.assertLess(content.index("taskkill /IM MangoOverlay.exe"),
                        content.index("robocopy"))

    def test_no_eager_overlay_start_in_agents(self):
        for rel in ("client-2.0/client/gui_agent.py",
                    "client-2.0/client/mangoengine/agent.py"):
            text = Path(ROOT, rel).read_text(encoding="utf-8")
            self.assertIn("overlay.bind(", text, rel)
            self.assertNotIn("overlay.start(", text, rel)

    def test_build_fails_loudly_without_overlay_source(self):
        text = Path(ROOT, "client-setup-2.0/build_client_setup.ps1"
                    ).read_text(encoding="utf-8-sig")
        self.assertIn("khong phat hanh client voi overlay cu", text)
        self.assertEqual(text.count("$overlayCs ="), 1)


if __name__ == "__main__":
    unittest.main()
