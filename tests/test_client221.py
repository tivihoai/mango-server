"""Test Client 2.2.1 — bao mat: DPAPI, scope thu hep, cam tat TLS voi
host public, enroll bat buoc co ma, Tunnel da go, xoay secret.

Chay duoc tren Linux (khong can Windows): DPAPI tren Linux bao loi
(DPAPIError) — test kiem tra dung hanh vi do; tren Windows, protect /
unprotect chay that qua ctypes.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "client-2.0", "client"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))

from mangoengine import users as users_mod
from mangoengine.config import Config as EngineConfig
from mangoengine.core import tunnel_info, tunnel_status
from mangoengine.dpapi import (
    DPAPIError,
    decrypt_if_protected,
    is_available as dpapi_available,
    is_protected,
    protect as dpapi_protect,
    unprotect as dpapi_unprotect,
)
from mangoclient.config import ClientConfig, DEFAULT_ALLOWED_TOOLS


def _client_config(**overrides):
    fd, path = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    data = {"server_host": "example.com", "server_port": 8443,
            "use_tls": True, "machine_id": "mango_test",
            "machine_secret": "", "machine_name": "PC-test"}
    data.update(overrides)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return ClientConfig(path)


class TestDpapiHelpers(unittest.TestCase):
    def test_is_protected_prefix(self):
        self.assertTrue(is_protected("dpapi:AAAA"))
        self.assertFalse(is_protected("plaintext"))
        self.assertFalse(is_protected(""))

    def test_decrypt_passthrough_plaintext(self):
        plain, was = decrypt_if_protected("mat-khau-cu")
        self.assertEqual(plain, "mat-khau-cu")
        self.assertFalse(was)

    @unittest.skipIf(dpapi_available(), "Chi chay tren may khong co DPAPI")
    def test_protect_raises_off_windows(self):
        with self.assertRaises(DPAPIError):
            dpapi_protect("secret")
        with self.assertRaises(DPAPIError):
            dpapi_unprotect("dpapi:AAAA")

    @unittest.skipUnless(dpapi_available(), "Chi chay tren Windows")
    def test_protect_unprotect_roundtrip_windows(self):
        protected = dpapi_protect("bi-mat-123")
        self.assertTrue(is_protected(protected))
        self.assertEqual(dpapi_unprotect(protected), "bi-mat-123")
        plain, was = decrypt_if_protected(protected)
        self.assertEqual(plain, "bi-mat-123")
        self.assertTrue(was)


class TestClientConfigSecret(unittest.TestCase):
    def test_set_get_secret_roundtrip(self):
        cfg = _client_config()
        cfg.set_machine_secret("s3cr3t-moi")
        self.assertEqual(cfg.get_machine_secret(), "s3cr3t-moi")
        self.assertTrue(cfg.enrolled)
        self.assertGreater(cfg.data["secret_created_at"], 0)
        # Tuoi secret vua tao ~ 0 ngay.
        self.assertLess(cfg.secret_age_days(), 1)

    def test_legacy_plaintext_secret_readable(self):
        cfg = _client_config(machine_secret="plaintext-cu")
        self.assertEqual(cfg.get_machine_secret(), "plaintext-cu")
        self.assertFalse(cfg.secret_is_protected())
        self.assertTrue(cfg.enrolled)

    def test_old_secret_without_timestamp_is_infinitely_old(self):
        # May cu chua co secret_created_at -> coi nhu qua han, client
        # se tu xoay ngay khi noi Server lan dau.
        cfg = _client_config(machine_secret="cu", secret_created_at=0)
        self.assertEqual(cfg.secret_age_days(), float("inf"))


class TestTlsEnforcement(unittest.TestCase):
    def test_public_host_no_tls_rejected(self):
        cfg = _client_config(server_host="example.com", use_tls=False)
        with self.assertRaises(ValueError):
            _ = cfg.server_ws_url
        with self.assertRaises(ValueError):
            _ = cfg.server_enroll_url

    def test_localhost_and_lan_ok_without_tls(self):
        for host in ("localhost", "127.0.0.1", "192.168.1.5", "10.0.0.9",
                     "172.16.4.2", "may-lan.local"):
            cfg = _client_config(server_host=host, use_tls=False)
            self.assertTrue(cfg.server_ws_url.startswith("ws://"))

    def test_public_host_with_tls_ok(self):
        cfg = _client_config(server_host="example.com", use_tls=True)
        self.assertTrue(cfg.server_ws_url.startswith("wss://"))


class TestFullScope(unittest.TestCase):
    # Server 1.3.3: scope mac dinh FULL 100 tool (duyet may moi la
    # cong; pending khong goi duoc tool nao). Profile Restricted 62
    # tool nam phia Server (toolgroups.RESTRICTED_SCOPE).
    def test_default_scope_is_113(self):
        self.assertEqual(len(DEFAULT_ALLOWED_TOOLS), 113)
        self.assertEqual(len(set(DEFAULT_ALLOWED_TOOLS)), 113)

    def test_full_tools_in_default(self):
        for tool in ("powershell", "run_command", "registry_set",
                     "registry_get", "control_login", "control_logout",
                     "user_add", "user_remove", "switch_user",
                     "auto_logon_enable", "auto_logon_disable",
                     "write_text_file", "copy_file", "move_file",
                     "delete_file", "kill_process", "terminate_process",
                     "tunnel_info"):
            self.assertIn(tool, DEFAULT_ALLOWED_TOOLS)
        # config_set_user_password khong thuoc 100 tool Server biet.
        self.assertNotIn("config_set_user_password",
                         DEFAULT_ALLOWED_TOOLS)

    def test_basic_remote_control_kept(self):
        for tool in ("mango_status", "screenshot", "system_info",
                     "mouse_click", "keyboard_type", "desktop_click",
                     "desktop_type", "open_path", "clipboard_get_text"):
            self.assertIn(tool, DEFAULT_ALLOWED_TOOLS)

    def test_example_json_matches_default(self):
        example = os.path.join(os.path.dirname(__file__), "..", "client-2.0",
                               "client", "server-client.example.json")
        data = json.load(open(example, encoding="utf-8"))
        self.assertEqual(sorted(data["server_allowed_tools"]),
                         sorted(DEFAULT_ALLOWED_TOOLS))


class TestEnrollByUrlRemoved(unittest.TestCase):
    def test_no_enroll_by_url(self):
        import mangoclient.agent as agent_mod
        self.assertFalse(hasattr(agent_mod, "enroll_by_url"))
        with self.assertRaises(ImportError):
            from mangoclient.agent import enroll_by_url  # noqa: F401

    def test_no_enroll_request_url_in_config(self):
        cfg = _client_config()
        self.assertFalse(hasattr(cfg, "server_enroll_request_url"))


class TestTunnelRemoved(unittest.TestCase):
    def test_tunnel_py_gone(self):
        tunnel_py = os.path.join(os.path.dirname(__file__), "..",
                                 "client-2.0", "client", "mangoengine",
                                 "tunnel.py")
        self.assertFalse(os.path.exists(tunnel_py))

    def test_tunnel_status_reports_removed(self):
        cfg = EngineConfig.load_from(_engine_config_path())
        st = tunnel_status(cfg)
        self.assertTrue(st["removed"])
        self.assertFalse(st["enabled"])
        self.assertFalse(st["running"])
        info = tunnel_info(cfg)
        self.assertTrue(info["removed"])

    def test_set_tunnel_enable_raises(self):
        cfg = EngineConfig.load_from(_engine_config_path())
        with self.assertRaises(ValueError):
            cfg.set_tunnel(True)
        # Tat thi duoc (ghi enabled=False).
        cfg.set_tunnel(False)
        self.assertFalse(cfg.tunnel_settings()["enabled"])


def _engine_config_path():
    fd, path = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    data = {"permissions": {}, "launch_allowlist": [], "lock": {},
            "tunnel": {"enabled": False, "port": 8768}, "users": [],
            "clients": [], "desktop_binary": "", "audit_log": ""}
    with open(path, "w") as f:
        json.dump(data, f)
    return path


class TestUsersDpapi(unittest.TestCase):
    def test_add_and_get_password(self):
        lst = []
        users_mod.add(lst, "admin", "mat-khau-123")
        self.assertEqual(users_mod.get_password(lst[0]), "mat-khau-123")
        # Khong bao gio luu password dang hien trong list_public.
        self.assertNotIn("mat-khau-123",
                         json.dumps(users_mod.list_public(lst)))

    def test_set_password_roundtrip(self):
        lst = []
        users_mod.add(lst, "admin", "cu")
        users_mod.set_password(lst, username="admin", password="moi-456")
        self.assertEqual(users_mod.get_password(lst[0]), "moi-456")

    def test_migrate_returns_zero_off_windows(self):
        lst = [{"username": "a", "password": "plain", "default": True}]
        if dpapi_available():
            self.skipTest("Chi kiem tra tren may khong co DPAPI")
        self.assertEqual(users_mod.migrate_passwords(lst), 0)
        self.assertEqual(lst[0]["password"], "plain")


if __name__ == "__main__":
    unittest.main()
