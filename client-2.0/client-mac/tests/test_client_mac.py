#!/usr/bin/env python3
"""Test hoi quy cho client macOS 2.2.2 (chay tren Linux, khong can Mac
that): version dong bo, config/scope mac dinh, Keychain fallback,
Ed25519 verify, giai ma PNG, updater script, DirectEngine, cu phap
.sh, run_client --help.

Day la ban viet lai thanh file cua bo kiem chung ad-hoc dung cho
2.2.1 (py_compile, Ed25519 vectors, PNG round-trip, install.sh voi
launchctl gia) — cac muc do bao phu nhu cu, nhung gio chay duoc bang
1 lenh va dem duoc so test.

Chay (can websockets + cryptography trong venv rieng):
    /tmp/mango-venv/bin/python tests/test_client_mac.py
"""
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLIENT_MAC_DIR = HERE.parent
sys.path.insert(0, str(CLIENT_MAC_DIR))


def _make_config(tmpdir, **overrides):
    from mangoclient.config import ClientConfig
    cfg_path = Path(tmpdir) / "server-client.json"
    data = {"server_host": "127.0.0.1", "server_port": 18799,
            "use_tls": False, "machine_id": "mac-test",
            "machine_secret": ""}
    data.update(overrides)
    cfg_path.write_text(json.dumps(data), encoding="utf-8")
    return ClientConfig(str(cfg_path))


class TestVersionConsistency(unittest.TestCase):
    def test_all_versions_are_2_2_4(self):
        from mangoclient import VERSION as client_version
        from mangoengine import core, server_tools
        self.assertEqual(client_version, "2.2.4")
        self.assertEqual(core.VERSION, "2.2.4")
        self.assertEqual(server_tools.VERSION, "2.2.4")

    def test_config_reports_running_version(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d)
            self.assertEqual(cfg.client_version, "2.2.4")


class TestMacConfig(unittest.TestCase):
    def test_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d)
            self.assertEqual(len(cfg.data["server_allowed_tools"]), 86)
            self.assertEqual(cfg.data["heartbeat_seconds"], 30)
            self.assertEqual(cfg.data["call_timeout_seconds"], 60)
            self.assertEqual(cfg.data.get("selfheal"), {})
            self.assertEqual(cfg.data.get("server_fallback_urls"), [])

    def test_ws_url_candidates_primary_only_by_default(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d)
            self.assertEqual(cfg.ws_url_candidates(),
                             ["ws://127.0.0.1:18799/ws"])

    def test_tls_required_for_public_host(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d, server_host="example.com", use_tls=False)
            with self.assertRaises(ValueError):
                _ = cfg.server_ws_url

    def test_scope_matches_example_file(self):
        example = json.loads(
            (CLIENT_MAC_DIR / "server-client.example.json")
            .read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d)
            self.assertEqual(
                sorted(cfg.data["server_allowed_tools"]),
                sorted(example["server_allowed_tools"]))

    def test_secret_age_unknown_is_infinite(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d, secret_created_at=0)
            self.assertEqual(cfg.secret_age_days(), float("inf"))


class TestKeychainFallback(unittest.TestCase):
    def test_plaintext_not_protected(self):
        from mangoengine.keychain import is_protected, marker
        self.assertFalse(is_protected("plaintext-cu"))
        self.assertTrue(marker().startswith("keychain:com.mango.client:"))

    def test_set_get_roundtrip_without_keychain(self):
        # Tren Linux khong co lenh `security` -> Keychain khong dung
        # duoc -> client roi ve plaintext kem canh bao, van chay duoc.
        from mangoengine.keychain import is_available
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d)
            cfg.set_machine_secret("s3cr3t-moi")
            self.assertEqual(cfg.get_machine_secret(), "s3cr3t-moi")
            if not is_available():
                self.assertFalse(cfg.secret_is_protected())

    def test_decrypt_plaintext_passthrough(self):
        from mangoengine.keychain import decrypt_if_protected
        plain, was_protected = decrypt_if_protected("plaintext-cu")
        self.assertEqual(plain, "plaintext-cu")
        self.assertFalse(was_protected)


class TestEd25519(unittest.TestCase):
    def test_verify_garbage_is_false(self):
        from mangoclient.ed25519_verify import verify, verify_package
        self.assertFalse(verify(b"\x00" * 32, b"hello", b"\x00" * 64))
        self.assertFalse(verify_package("", "2.2.2", "00" * 32, "AA=="))

    def test_verify_roundtrip_with_real_keypair(self):
        # Ky bang `cryptography` (chi co trong venv test), verify bang
        # module thuan Python cua client — giong tests/test_ed25519.py.
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey)
        from cryptography.hazmat.primitives.serialization import (
            Encoding, PrivateFormat, PublicFormat, NoEncryption)
        from mangoclient.ed25519_verify import (
            signed_payload, verify, verify_package)
        priv = Ed25519PrivateKey.generate()
        pub = priv.public_key()
        pem = pub.public_bytes(
            Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()
        msg = signed_payload("2.2.2", "ab" * 32)
        sig = priv.sign(msg)
        self.assertTrue(verify(
            pub.public_bytes(Encoding.Raw, PublicFormat.Raw), msg, sig))
        self.assertTrue(verify_package(pem, "2.2.2", "ab" * 32,
                                        __import__("base64").b64encode(sig).decode()))
        # Sua 1 byte chu ky / doi version -> False.
        bad = bytearray(sig)
        bad[0] ^= 1
        self.assertFalse(verify(
            pub.public_bytes(Encoding.Raw, PublicFormat.Raw), msg, bytes(bad)))
        self.assertFalse(verify_package(pem, "2.2.1", "ab" * 32,
                                         __import__("base64").b64encode(sig).decode()))

    def test_signed_payload_deterministic(self):
        from mangoclient.ed25519_verify import signed_payload
        self.assertEqual(signed_payload("2.2.2", "ab" * 32),
                         signed_payload("2.2.2", "ab" * 32))
        self.assertNotEqual(signed_payload("2.2.2", "ab" * 32),
                            signed_payload("2.2.1", "ab" * 32))


def _make_1x1_png_rgba():
    """PNG 1x1 RGBA do (filter 0) — dung de test giai ma PNG thuan Python."""
    def chunk(kind, data):
        out = kind + data
        return struct.pack(">I", len(data)) + out + struct.pack(
            ">I", zlib.crc32(out) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
    raw = b"\x00" + bytes([255, 0, 0, 255])  # filter 0 + pixel do
    idat = zlib.compress(raw)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", idat) + chunk(b"IEND", b""))


class TestPngDecode(unittest.TestCase):
    def test_decode_1x1_rgba(self):
        from mangoengine.core import _decode_png
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.png"
            p.write_bytes(_make_1x1_png_rgba())
            w, h, px = _decode_png(str(p))
            self.assertEqual((w, h), (1, 1))
            self.assertEqual(px, bytes([255, 0, 0, 255]))

    def test_bad_magic_raises(self):
        from mangoengine.core import _decode_png
        from mangoengine.errors import MangoError
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.png"
            p.write_bytes(b"khong phai png")
            with self.assertRaises(MangoError):
                _decode_png(str(p))


class TestUpdater(unittest.TestCase):
    def test_render_script_uses_launchd(self):
        from mangoclient.updater import render_update_script
        _name, content = render_update_script(
            "/tmp/staging", "/Users/x/Applications/MangoClient",
            "python3 run_client.py", False, 1234)
        self.assertIn("launchctl kickstart", content)
        self.assertIn("com.mango.client", content)
        self.assertIn('cp -R "$STAGING/." "$TARGET/"', content)

    def test_render_script_restart_adds_reboot(self):
        from mangoclient.updater import render_update_script
        _name, content = render_update_script(
            "/tmp/staging", "/Users/x/Applications/MangoClient",
            "", True, 1234)
        self.assertIn("shutdown -r +1", content)

    def test_default_restart_cmd_points_at_run_client(self):
        from mangoclient.updater import default_restart_cmd
        cmd = default_restart_cmd("/Users/x/Applications/MangoClient",
                                  "/Users/x/cfg/server-client.json")
        self.assertIn("run_client.py", cmd)
        self.assertIn("server-client.json", cmd)


class TestDirectEngine(unittest.TestCase):
    def test_dispatch_table_covers_control_tools(self):
        from mangoengine import core
        from mangoengine.direct_engine import build_dispatch_table
        table = build_dispatch_table()
        for name in sorted(core.CONTROL_TOOLS):
            self.assertIn(name, table)

    def test_mango_status_reports_2_2_4(self):
        import json as _json
        from mangoengine.config import Config as EngineConfig
        from mangoengine.direct_engine import DirectEngine
        with tempfile.TemporaryDirectory() as d:
            cfg_path = Path(d) / "server-client.json"
            cfg_path.write_text(_json.dumps({}), encoding="utf-8")
            engine_cfg = EngineConfig.load_from(str(cfg_path))
            local = DirectEngine(engine_cfg)
            self.assertTrue(local.initialize())
            result = local.call_tool("mango_status", {})
            text = result["content"][0]["text"]
            self.assertEqual(_json.loads(text)["version"], "2.2.4")


class TestShellScripts(unittest.TestCase):
    def test_install_uninstall_syntax(self):
        for name in ("install.sh", "uninstall.sh"):
            proc = subprocess.run(
                ["sh", "-n", str(CLIENT_MAC_DIR / name)],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, f"{name}: {proc.stderr}")

    def test_install_mentions_new_version(self):
        text = (CLIENT_MAC_DIR / "install.sh").read_text(encoding="utf-8")
        self.assertIn("2.2.4", text)


class TestRunClientHelp(unittest.TestCase):
    def test_help_exits_zero(self):
        proc = subprocess.run(
            [sys.executable, str(CLIENT_MAC_DIR / "run_client.py"), "--help"],
            capture_output=True, text=True, timeout=30,
            cwd=str(CLIENT_MAC_DIR))
        self.assertEqual(proc.returncode, 0)
        self.assertIn("2.2.4", proc.stdout)




def _engine_config(tmpdir):
    from mangoengine.config import Config as EngineConfig
    p = Path(tmpdir) / "server-client.json"
    p.write_text(json.dumps({}), encoding="utf-8")
    return EngineConfig.load_from(str(p))


class TestScope223(unittest.TestCase):
    NEW_TOOLS = [
        "run_command", "write_text_file", "copy_file", "move_file",
        "delete_file", "kill_process", "terminate_process",
        "mouse_drag", "mouse_path", "find_text_on_screen",
        "read_window_text", "save_workflow", "run_workflow",
        "run_saved_workflow", "delete_workflow", "auto_logon_status",
        "control_login", "control_logout",
        "desktop_status", "desktop_snapshot", "desktop_find", "desktop_get",
        "desktop_click", "desktop_double_click", "desktop_right_click",
        "desktop_type", "desktop_set_value", "desktop_clear",
        "desktop_select", "desktop_toggle", "desktop_scroll",
        "desktop_press", "desktop_launch", "desktop_list_apps",
        "desktop_list_windows", "desktop_focus_window", "desktop_wait",
        "desktop_clipboard_get", "desktop_clipboard_set",
        "ui_click", "ui_set_text", "ui_get_text", "find_controls",
        "registry_get", "registry_set", "set_display_resolution",
    ]
    STUB_TOOLS_NOT_IN_SCOPE = [
        "powershell", "set_busy_overlay", "click_control", "click_label",
        "multi_click", "set_control_text", "get_control_text",
        "user_add", "user_remove", "user_set_default", "switch_user",
        "auto_logon_enable", "auto_logon_disable",
        "config_set_user_password", "tunnel_info",
    ]

    def test_scope_has_86_tools(self):
        from mangoclient.config import DEFAULT_ALLOWED_TOOLS
        self.assertEqual(len(DEFAULT_ALLOWED_TOOLS), 86)
        self.assertEqual(len(set(DEFAULT_ALLOWED_TOOLS)), 86)

    def test_new_tools_in_scope(self):
        from mangoclient.config import DEFAULT_ALLOWED_TOOLS
        for name in self.NEW_TOOLS:
            self.assertIn(name, DEFAULT_ALLOWED_TOOLS)

    def test_stubs_stay_out_of_scope(self):
        from mangoclient.config import DEFAULT_ALLOWED_TOOLS
        for name in self.STUB_TOOLS_NOT_IN_SCOPE:
            self.assertNotIn(name, DEFAULT_ALLOWED_TOOLS)

    def test_scope_migrates_old_config(self):
        from mangoclient.config import ClientConfig, DEFAULT_ALLOWED_TOOLS
        old_scope = list(DEFAULT_ALLOWED_TOOLS[:40])
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "server-client.json"
            p.write_text(json.dumps({
                "server_host": "127.0.0.1",
                "server_port": 8443,
                "server_allowed_tools": old_scope,
                "client_version": "2.2.2",
            }), encoding="utf-8")
            cfg = ClientConfig(str(p))
            self.assertEqual(sorted(cfg.data["server_allowed_tools"]),
                             sorted(DEFAULT_ALLOWED_TOOLS))
            self.assertEqual(cfg.data["client_version"], "2.2.4")
            saved = json.loads(p.read_text(encoding="utf-8"))
            self.assertEqual(saved["client_version"], "2.2.4")
            self.assertEqual(sorted(saved["server_allowed_tools"]),
                             sorted(DEFAULT_ALLOWED_TOOLS))

    def test_scope_not_reexpanded_from_2_2_3(self):
        # Len 2.2.4 tu 2.2.3: scope da thu hep tren dashboard phai
        # giu nguyen, chi cap nhat client_version.
        from mangoclient.config import ClientConfig
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "server-client.json"
            p.write_text(json.dumps({
                "server_host": "127.0.0.1",
                "server_allowed_tools": ["system_info"],
                "client_version": "2.2.3",
            }), encoding="utf-8")
            cfg = ClientConfig(str(p))
            self.assertEqual(cfg.data["server_allowed_tools"], ["system_info"])
            self.assertEqual(cfg.data["client_version"], "2.2.4")

    def test_scope_not_changed_when_current(self):
        from mangoclient.config import ClientConfig
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "server-client.json"
            p.write_text(json.dumps({
                "server_host": "127.0.0.1",
                "server_allowed_tools": ["system_info"],
                "client_version": "2.2.4",
            }), encoding="utf-8")
            cfg = ClientConfig(str(p))
            self.assertEqual(cfg.data["server_allowed_tools"], ["system_info"])
            self.assertEqual(cfg.data["client_version"], "2.2.4")


class TestAppleScriptBuilders(unittest.TestCase):
    def test_list_windows_script_has_no_outlines(self):
        from mangoengine.core import _list_windows_script
        script = _list_windows_script()
        self.assertNotIn("outLines", script)
        self.assertIn("resLines", script)
        self.assertIn("System Events", script)

    def test_ui_elements_script_has_position_fields(self):
        from mangoengine.core import _ui_elements_script
        for title in (None, "Safari"):
            script = _ui_elements_script(title)
            self.assertNotIn("outLines", script)
            self.assertIn("resLines", script)
            self.assertIn("position of el", script)
            self.assertIn("size of el", script)
        self.assertIn("Safari", _ui_elements_script("Safari"))


class TestDesktopLabels(unittest.TestCase):
    def setUp(self):
        from mangoengine import desktop_mac
        desktop_mac._DESKTOP_LABELS = []

    def test_refresh_and_lookup(self):
        from mangoengine import desktop_mac
        els = desktop_mac._desktop_refresh([
            {"role": "button", "title": "OK", "x": 10, "y": 20,
             "width": 100, "height": 30}])
        self.assertEqual([e["label"] for e in els], [1])
        self.assertEqual(desktop_mac._desktop_lookup(1)["title"], "OK")
        self.assertEqual(desktop_mac._desktop_lookup("1")["title"], "OK")
        with self.assertRaises(Exception):
            desktop_mac._desktop_lookup(99)

    def test_center_requires_size(self):
        from mangoengine import desktop_mac
        self.assertEqual(desktop_mac._desktop_center(
            {"x": 10, "y": 20, "width": 100, "height": 30}), (60, 35))
        with self.assertRaises(Exception):
            desktop_mac._desktop_center(
                {"x": 10, "y": 20, "width": 0, "height": 0})

    def test_click_uses_cached_label(self):
        from unittest import mock
        from mangoengine import core, desktop_mac
        desktop_mac._desktop_refresh([
            {"role": "button", "title": "OK", "x": 10, "y": 20,
             "width": 100, "height": 30}])
        with tempfile.TemporaryDirectory() as d:
            cfg = _engine_config(d)
            with mock.patch.object(core, "mouse_click",
                                   return_value={"ok": True}) as mc:
                res = desktop_mac.desktop_click(cfg, 1)
            mc.assert_called_once_with(cfg, 60, 35, "left", 1)
            self.assertTrue(res["ok"])

    def test_desktop_tools_visible_in_core_namespace(self):
        from mangoengine import core
        for name in core.CONTROL_TOOLS:
            if name.startswith("desktop_"):
                self.assertTrue(callable(getattr(core, name, None)), name)


class TestRegistryDefaults(unittest.TestCase):
    def test_registry_get_builds_defaults_read(self):
        from unittest import mock
        from mangoengine import core
        with tempfile.TemporaryDirectory() as d:
            cfg = _engine_config(d)
            with mock.patch.object(core, "_run",
                                   return_value=(0, "1\n", "")) as run:
                res = core.registry_get(cfg, "com.apple.dock", "autohide")
            run.assert_called_once_with(
                ["defaults", "read", "com.apple.dock", "autohide"], timeout=15)
            self.assertEqual(res["domain"], "com.apple.dock")
            self.assertEqual(res["value"], "1")

    def test_registry_set_maps_bool(self):
        from unittest import mock
        from mangoengine import core
        with tempfile.TemporaryDirectory() as d:
            cfg = _engine_config(d)
            with mock.patch.object(core, "_run",
                                   return_value=(0, "", "")) as run:
                res = core.registry_set(cfg, "com.apple.dock", "autohide", True)
            run.assert_called_once_with(
                ["defaults", "write", "com.apple.dock", "autohide", "-bool",
                 "true"], timeout=15)
            self.assertTrue(res["ok"])

    def test_registry_rejects_windows_paths(self):
        from mangoengine import core
        from mangoengine.errors import MangoError
        with tempfile.TemporaryDirectory() as d:
            cfg = _engine_config(d)
            with self.assertRaises(MangoError):
                core.registry_get(cfg, "HKCU\\Software\\Foo", "Bar")


class TestFileOpsRoundTrip(unittest.TestCase):
    def test_write_copy_move_delete(self):
        from mangoengine import core
        with tempfile.TemporaryDirectory() as d:
            cfg = _engine_config(d)
            src = str(Path(d) / "a.txt")
            core.write_text_file(cfg, src, "hello", overwrite=True)
            self.assertEqual(core.read_text_file(cfg, src)["text"], "hello")
            dst = str(Path(d) / "b.txt")
            core.copy_file(cfg, src, dst)
            core.move_file(cfg, dst, str(Path(d) / "c.txt"))
            self.assertTrue(Path(d, "c.txt").exists())
            core.delete_file(cfg, str(Path(d) / "c.txt"))
            self.assertFalse(Path(d, "c.txt").exists())




class TestCodelessEnroll(unittest.TestCase):
    def _enroll_with_fake_server(self, token, **overrides):
        from unittest import mock
        from mangoclient import agent
        captured = {}
        def fake_post(url, payload):
            captured["url"] = url
            captured["payload"] = payload
            return {"ok": True, "machine_id": "m-new",
                    "secret": "s-new", "status": "pending"}
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_config(td, machine_id="", machine_secret="",
                               **overrides)
            with mock.patch.object(agent, "_post_json", fake_post):
                data = agent.enroll(cfg, token, "may-moi", "")
            saved = json.loads(
                (Path(td) / "server-client.json").read_text(encoding="utf-8"))
        return captured, data, cfg, saved

    def test_enroll_without_code_omits_token_and_clears_stale(self):
        captured, data, cfg, saved = self._enroll_with_fake_server(
            "", enrollment_token="ma-cu-stale")
        self.assertNotIn("enrollment_token", captured["payload"])
        self.assertEqual(data["status"], "pending")
        self.assertEqual(cfg.data["machine_id"], "m-new")
        self.assertNotIn("enrollment_token", cfg.data)
        self.assertNotIn("enrollment_token", saved)

    def test_enroll_with_code_passes_token_for_old_server(self):
        captured, data, cfg, saved = self._enroll_with_fake_server("ma-cu")
        self.assertEqual(captured["payload"]["enrollment_token"], "ma-cu")
        self.assertNotIn("enrollment_token", saved)

    def test_run_client_and_installer_need_no_code(self):
        root = CLIENT_MAC_DIR
        run = (root / "run_client.py").read_text(encoding="utf-8")
        self.assertNotIn("Chua enroll va khong co ma dang ky", run)
        self.assertIn("tu enroll khong can ma", run)
        self.assertIn("pending", run)
        install = (root / "install.sh").read_text(encoding="utf-8")
        self.assertIn("Khong can ma dang ky", install)
        self.assertNotIn("lay ma dang ky tren dashboard", install)
        # Cai lai giu identity + xoa ma cu: logic trong install.sh.
        self.assertIn('cfg.pop("enrollment_token", None)', install)
        self.assertIn('cfg.get("machine_id")', install)

if __name__ == "__main__":
    unittest.main(verbosity=2)
