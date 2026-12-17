#!/usr/bin/env python3
"""Test hoi quy cho client Linux 2.2.2 (chay tren Linux, khong can
Ubuntu desktop that): version dong bo, config/scope mac dinh, Secret
Service fallback, Ed25519 verify, giai ma PNG, updater script,
DirectEngine, cu phap .sh, run_client --help, install.sh end-to-end
voi systemd gia lap, system_info/user_list/run_command that tren Linux.

Day la ban port tu tests/test_client_mac.py (2.2.2) — cac muc do bao
phu nhu cu, them test Linux-native (tool that + install end-to-end).

Chay (can websockets + cryptography trong venv rieng):
    /tmp/mango-venv/bin/python tests/test_client_linux.py
"""
import getpass
import json
import pathlib
import os
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
CLIENT_LINUX_DIR = HERE.parent
sys.path.insert(0, str(CLIENT_LINUX_DIR))


def _make_config(tmpdir, **overrides):
    from mangoclient.config import ClientConfig
    cfg_path = Path(tmpdir) / "server-client.json"
    data = {"server_host": "127.0.0.1", "server_port": 18799,
            "use_tls": False, "machine_id": "linux-test",
            "machine_secret": ""}
    data.update(overrides)
    cfg_path.write_text(json.dumps(data), encoding="utf-8")
    return ClientConfig(str(cfg_path))


def _make_engine(tmpdir):
    """DirectEngine that voi config mac dinh (quyen admin=True)."""
    from mangoengine.config import Config as EngineConfig
    from mangoengine.direct_engine import DirectEngine
    cfg_path = Path(tmpdir) / "server-client.json"
    cfg_path.write_text(json.dumps({}), encoding="utf-8")
    return DirectEngine(EngineConfig.load_from(str(cfg_path)))


def _call_text(local, name, args=None):
    result = local.call_tool(name, args or {})
    return json.loads(result["content"][0]["text"])


class TestVersionConsistency(unittest.TestCase):
    def test_all_versions_are_2_2_3(self):
        from mangoclient import VERSION as client_version
        from mangoengine import core, server_tools
        self.assertEqual(client_version, "2.3.1")
        self.assertEqual(core.VERSION, "2.3.1")
        self.assertEqual(server_tools.VERSION, "2.3.1")

    def test_config_reports_running_version(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d)
            self.assertEqual(cfg.client_version, "2.3.1")


class TestLinuxConfig(unittest.TestCase):
    def test_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d)
            self.assertEqual(len(cfg.data["server_allowed_tools"]), 72)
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
            (CLIENT_LINUX_DIR / "server-client.example.json")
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

    def test_save_chmod_600(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d)
            cfg.save()
            mode = stat.S_IMODE(os.stat(cfg.path).st_mode)
            self.assertEqual(mode, 0o600)


class TestSecretStoreFallback(unittest.TestCase):
    def test_plaintext_not_protected(self):
        from mangoengine.secretstore import is_protected, marker
        self.assertFalse(is_protected("plaintext-cu"))
        self.assertTrue(marker().startswith("secret-service:com.mango.client:"))

    def test_set_get_roundtrip_without_secret_service(self):
        # Tren may dev khong co lenh `secret-tool` -> Secret Service
        # khong dung duoc -> client roi ve plaintext kem canh bao,
        # van chay duoc (file config quyen 600).
        from mangoengine.secretstore import is_available
        with tempfile.TemporaryDirectory() as d:
            cfg = _make_config(d)
            cfg.set_machine_secret("s3cr3t-moi")
            self.assertEqual(cfg.get_machine_secret(), "s3cr3t-moi")
            if not is_available():
                self.assertFalse(cfg.secret_is_protected())

    def test_decrypt_plaintext_passthrough(self):
        from mangoengine.secretstore import decrypt_if_protected
        plain, was_protected = decrypt_if_protected("plaintext-cu")
        self.assertEqual(plain, "plaintext-cu")
        self.assertFalse(was_protected)

    def test_protect_without_secret_tool_raises(self):
        from mangoengine.secretstore import SecretStoreError, protect
        if shutil.which("secret-tool") is None:
            with self.assertRaises(SecretStoreError):
                protect("x")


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

    def test_encode_decode_roundtrip(self):
        from mangoengine.core import _decode_png, _encode_png_rgba
        rgba = bytes([10, 20, 30, 255, 200, 100, 50, 128])
        data = _encode_png_rgba(2, 1, rgba)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.png"
            p.write_bytes(data)
            w, h, px = _decode_png(str(p))
            self.assertEqual((w, h), (2, 1))
            self.assertEqual(px, rgba)


class TestUpdater(unittest.TestCase):
    def test_render_script_uses_systemd(self):
        from mangoclient.updater import render_update_script
        _name, content = render_update_script(
            "/tmp/staging", "/home/x/.local/share/MangoClient",
            "python3 run_client.py", False, 1234)
        self.assertIn("systemctl --user restart", content)
        self.assertIn("mango-client.service", content)
        self.assertIn('cp -R "$STAGING/." "$TARGET/"', content)

    def test_render_script_restart_adds_reboot(self):
        from mangoclient.updater import render_update_script
        _name, content = render_update_script(
            "/tmp/staging", "/home/x/.local/share/MangoClient",
            "", True, 1234)
        self.assertIn("shutdown -r +1", content)

    def test_updater_escapes_systemd_cgroup(self):
        # 2.3.1: updater phai chay qua systemd-run --user, neu khong
        # systemd giet no cung cgroup khi client thoat code 0.
        import mangoclient.updater as upd
        src = pathlib.Path(upd.__file__).read_text(encoding="utf-8")
        self.assertIn("systemd-run", src)
        self.assertIn("--collect", src)
        _name, content = upd.render_update_script(
            "/tmp/staging", "/home/x/.local/share/MangoClient",
            "", False, 1234)
        self.assertIn("updater.log", content)
        self.assertIn("backup-pre-upgrade", content)
        self.assertIn("systemctl --user stop", content)

    def test_default_restart_cmd_points_at_run_client(self):
        from mangoclient.updater import default_restart_cmd
        cmd = default_restart_cmd("/home/x/.local/share/MangoClient",
                                  "/home/x/.config/MangoClient/server-client.json")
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
        with tempfile.TemporaryDirectory() as d:
            local = _make_engine(d)
            self.assertTrue(local.initialize())
            result = local.call_tool("mango_status", {})
            text = result["content"][0]["text"]
            self.assertEqual(json.loads(text)["version"], "2.3.1")

    def test_windows_only_tools_return_platform_unsupported(self):
        with tempfile.TemporaryDirectory() as d:
            local = _make_engine(d)
            for name, args in (("powershell", {"command": "x"}),
                               ("registry_get", {"path": "x"}),
                               ("desktop_click", {}),
                               ("set_busy_overlay", {"active": True}),
                               ("ui_click", {"name": "x"})):
                result = local.call_tool(name, args)
                self.assertTrue(result.get("isError"), name)
                self.assertIn("PLATFORM_UNSUPPORTED",
                              result["content"][0]["text"], name)


class TestLinuxNativeTools(unittest.TestCase):
    """Tool Linux chay THAT tren may dev (khong can desktop that)."""

    def test_system_info_real(self):
        with tempfile.TemporaryDirectory() as d:
            local = _make_engine(d)
            info = _call_text(local, "system_info")
            self.assertIn("cpu_model", info)
            self.assertIn("distro", info)
            self.assertGreater(info.get("cpu_logical", 0), 0)
            self.assertGreater(info.get("memory_detail", [{}])[0].get("size_gb", 0), 0)
            self.assertIsInstance(info.get("disks"), list)

    def test_user_list_real(self):
        with tempfile.TemporaryDirectory() as d:
            local = _make_engine(d)
            info = _call_text(local, "user_list")
            names = [u["username"] for u in info["users"]]
            current = getpass.getuser()
            self.assertTrue(current in names or "root" in names,
                            f"user hien tai {current} khong co trong {names}")

    def test_run_command_echo(self):
        with tempfile.TemporaryDirectory() as d:
            local = _make_engine(d)
            info = _call_text(local, "run_command",
                              {"command": "echo hello-linux"})
            self.assertEqual(info["returncode"], 0)
            self.assertIn("hello-linux", info["stdout"])

    def test_screenshot_without_tools_reports_clear_error(self):
        # Gia lap may khong co cong cu chup man hinh nao.
        with tempfile.TemporaryDirectory() as d:
            local = _make_engine(d)
            with mock.patch("mangoengine.core.shutil.which",
                            return_value=None):
                result = local.call_tool("screenshot", {})
            self.assertTrue(result.get("isError"))
            self.assertIn("SCREENSHOT_FAILED", result["content"][0]["text"])

    def test_notify_without_notify_send_reports_clear_error(self):
        with tempfile.TemporaryDirectory() as d:
            local = _make_engine(d)
            with mock.patch("mangoengine.core.shutil.which",
                            return_value=None):
                result = local.call_tool("notify_on_screen",
                                         {"text": "hi"})
            self.assertTrue(result.get("isError"))
            self.assertIn("PLATFORM_UNSUPPORTED", result["content"][0]["text"])


class TestShellScripts(unittest.TestCase):
    def test_install_uninstall_syntax(self):
        for name in ("install.sh", "uninstall.sh"):
            proc = subprocess.run(
                ["sh", "-n", str(CLIENT_LINUX_DIR / name)],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, f"{name}: {proc.stderr}")

    def test_install_mentions_new_version(self):
        text = (CLIENT_LINUX_DIR / "install.sh").read_text(encoding="utf-8")
        self.assertIn("2.3.1", text)
        self.assertIn("mango-client.service", text)

    def test_service_file_valid_sections(self):
        text = (CLIENT_LINUX_DIR / "mango-client.service").read_text(
            encoding="utf-8")
        self.assertIn("[Unit]", text)
        self.assertIn("[Service]", text)
        self.assertIn("[Install]", text)
        self.assertIn("Restart=on-failure", text)


class TestInstallEndToEnd(unittest.TestCase):
    """Chay install.sh that voi HOME gia + systemctl gia lap, roi
    uninstall.sh --force. Khong can systemd that, khong can mang
    (--no-deps bo qua pip)."""

    def test_install_then_uninstall_with_fake_systemd(self):
        with tempfile.TemporaryDirectory() as fake_home:
            fake_bin = Path(fake_home) / "bin"
            fake_bin.mkdir()
            log_path = Path(fake_home) / "systemctl.log"
            fake_ctl = fake_bin / "systemctl"
            fake_ctl.write_text(
                "#!/bin/sh\n"
                f"echo \"$@\" >> {log_path}\n"
                "exit 0\n", encoding="utf-8")
            fake_ctl.chmod(0o755)
            env = dict(os.environ)
            env["HOME"] = fake_home
            env["PATH"] = str(fake_bin) + ":" + env["PATH"]
            install_dir = Path(fake_home) / ".local" / "share" / "MangoClient"
            proc = subprocess.run(
                ["sh", str(CLIENT_LINUX_DIR / "install.sh"),
                 "--server-url", "https://test-server.example:8443",
                 "--no-deps"],
                capture_output=True, text=True, timeout=120,
                cwd=str(CLIENT_LINUX_DIR), env=env)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue((install_dir / "run_client.py").exists())
            self.assertTrue((install_dir / "mangoclient" / "agent.py").exists())
            cfg_path = Path(fake_home) / ".config" / "MangoClient" / "server-client.json"
            self.assertTrue(cfg_path.exists())
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(cfg["server_host"], "test-server.example")
            self.assertEqual(cfg["server_port"], 8443)
            self.assertTrue(cfg["use_tls"])
            self.assertEqual(stat.S_IMODE(os.stat(cfg_path).st_mode), 0o600)
            service = Path(fake_home) / ".config" / "systemd" / "user" / "mango-client.service"
            self.assertTrue(service.exists())
            self.assertIn(str(install_dir), service.read_text(encoding="utf-8"))
            self.assertIn("daemon-reload", log_path.read_text(encoding="utf-8"))
            self.assertIn("mango-client.service",
                          log_path.read_text(encoding="utf-8"))
            # Go cai dat.
            proc = subprocess.run(
                ["sh", str(CLIENT_LINUX_DIR / "uninstall.sh"), "--force"],
                capture_output=True, text=True, timeout=60,
                cwd=str(CLIENT_LINUX_DIR), env=env)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertFalse(install_dir.exists())
            self.assertFalse(cfg_path.exists())
            self.assertFalse(service.exists())


class TestRunClientHelp(unittest.TestCase):
    def test_help_exits_zero(self):
        proc = subprocess.run(
            [sys.executable, str(CLIENT_LINUX_DIR / "run_client.py"), "--help"],
            capture_output=True, text=True, timeout=30,
            cwd=str(CLIENT_LINUX_DIR))
        self.assertEqual(proc.returncode, 0)
        self.assertIn("2.3.1", proc.stdout)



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
        root = CLIENT_LINUX_DIR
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
