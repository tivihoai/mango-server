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
    def test_all_versions_are_2_2_2(self):
        from mangoclient import VERSION as client_version
        from mangoengine import core, server_tools
        self.assertEqual(client_version, "2.2.2")
        self.assertEqual(core.VERSION, "2.2.2")
        self.assertEqual(server_tools.VERSION, "2.2.2")

    def test_config_reports_running_version(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d)
            self.assertEqual(cfg.client_version, "2.2.2")


class TestMacConfig(unittest.TestCase):
    def test_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d)
            self.assertEqual(len(cfg.data["server_allowed_tools"]), 40)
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

    def test_mango_status_reports_2_2_2(self):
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
            self.assertEqual(_json.loads(text)["version"], "2.2.2")


class TestShellScripts(unittest.TestCase):
    def test_install_uninstall_syntax(self):
        for name in ("install.sh", "uninstall.sh"):
            proc = subprocess.run(
                ["sh", "-n", str(CLIENT_MAC_DIR / name)],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, f"{name}: {proc.stderr}")

    def test_install_mentions_new_version(self):
        text = (CLIENT_MAC_DIR / "install.sh").read_text(encoding="utf-8")
        self.assertIn("2.2.2", text)


class TestRunClientHelp(unittest.TestCase):
    def test_help_exits_zero(self):
        proc = subprocess.run(
            [sys.executable, str(CLIENT_MAC_DIR / "run_client.py"), "--help"],
            capture_output=True, text=True, timeout=30,
            cwd=str(CLIENT_MAC_DIR))
        self.assertEqual(proc.returncode, 0)
        self.assertIn("2.2.2", proc.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
