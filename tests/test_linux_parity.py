"""Test Linux parity cho Mango Server (restart/snapshot/systemd/quyen
file/downloads/init). Chay tren Linux; cac test rieng POSIX tu skip
tren Windows. Khong dung systemd that: systemctl duoc mock."""
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))

from starlette.testclient import TestClient

from mangoserver import restore_worker, server_ops
from mangoserver.app import build_app
from mangoserver.packages import PackageSigner
from mangoserver.snapshots import SnapshotManager
from mangoserver.store import AuditLog, JsonStore, backup_data_file

POSIX = os.name != "nt"
REPO = Path(__file__).resolve().parent.parent


@unittest.skipUnless(POSIX, "POSIX only")
class TestRestartScriptSh(unittest.TestCase):
    def test_render_plain(self):
        script = server_ops.render_restart_script_sh(
            "/opt/mangoserver", "/opt/mangoserver/data", port=9443)
        self.assertTrue(script.startswith("#!/bin/sh"))
        self.assertIn("start_server.sh", script)
        self.assertIn("9443", script)
        self.assertIn("run_server.py", script)
        self.assertNotIn("powershell", script)
        self.assertNotIn("\r", script)

    def test_render_systemd(self):
        script = server_ops.render_restart_script_sh(
            "/opt/mangoserver", "/opt/mangoserver/data",
            unit="mangoserver.service")
        self.assertIn("systemctl restart mangoserver.service", script)
        self.assertNotIn("SIGTERM", script)

    def test_systemd_unit_env_validation(self):
        with mock.patch.dict(os.environ,
                             {"MANGO_SERVER_SYSTEMD_UNIT":
                              "mangoserver.service"}):
            self.assertEqual(server_ops.systemd_unit(),
                             "mangoserver.service")
        with mock.patch.dict(os.environ,
                             {"MANGO_SERVER_SYSTEMD_UNIT":
                              "x.service; rm -rf /"}):
            self.assertIsNone(server_ops.systemd_unit())
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(server_ops.systemd_unit())

    def test_schedule_writes_executable_sh_detached(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        data = root / "data"
        data.mkdir()
        with mock.patch.object(server_ops.subprocess, "Popen") as popen, \
                mock.patch.dict(os.environ, {}, clear=True):
            script = server_ops.schedule_server_restart(
                str(data), port=9443)
        self.assertTrue(script.endswith("restart_server.sh"))
        self.assertTrue(os.access(script, os.X_OK))
        self.assertIn("9443", Path(script).read_text())
        _args, kwargs = popen.call_args
        self.assertEqual(_args[0], ["/bin/sh", script])
        self.assertTrue(kwargs["start_new_session"])

    def test_ps1_render_keeps_port(self):
        script = server_ops.render_restart_script(r"C:\MangoMCPServer",
                                                  port=9443)
        self.assertIn("-Port 9443", script)
        self.assertIn("cong 9443 da ranh", script)
        self.assertIn("start_server.bat", script)


@unittest.skipUnless(POSIX, "POSIX only")
class TestRestoreWorkerLinux(unittest.TestCase):
    def test_root_files_include_linux(self):
        for name in ("start_server.sh", "stop_server.sh",
                     "restart_server.sh", "mangoserver.service",
                     "start_server.bat", "stop_server.ps1"):
            self.assertIn(name, restore_worker.ROOT_FILES)

    def test_norm_case_sensitive_on_posix(self):
        self.assertEqual(restore_worker._norm("/opt/Mango/Data"),
                         "/opt/Mango/Data")

    def test_copy_tree_preserves_modes(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        src = root / "src"
        src.mkdir()
        key = src / "signing_key.pem"
        key.write_text("k")
        os.chmod(key, 0o600)
        sh = src / "start_server.sh"
        sh.write_text("#!/bin/sh\n")
        os.chmod(sh, 0o755)
        dst = root / "dst"
        restore_worker._copy_tree(src, dst)
        self.assertEqual(stat.S_IMODE((dst / "signing_key.pem").stat()
                                      .st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((dst / "start_server.sh").stat()
                                      .st_mode), 0o755)

    def test_start_sh_and_systemd_modes(self):
        with mock.patch.object(restore_worker.subprocess, "Popen") as popen:
            popen.return_value.pid = 4242
            pid = restore_worker.start_server(
                {"start": {"mode": "sh", "sh": "/opt/mangoserver/start_server.sh"}})
        self.assertEqual(pid, 4242)
        args, kwargs = popen.call_args
        self.assertEqual(args[0],
                         ["/bin/sh", "/opt/mangoserver/start_server.sh"])
        self.assertTrue(kwargs["start_new_session"])

        with mock.patch.object(restore_worker.subprocess, "run") as run:
            restore_worker.start_server(
                {"start": {"mode": "systemd", "unit": "mangoserver.service"}})
        self.assertEqual(run.call_args[0][0],
                         ["systemctl", "start", "mangoserver.service"])

    def test_stop_systemd_mode(self):
        plan = {"data_dir": "/opt/mangoserver/data",
                "stop": {"mode": "systemd", "unit": "mangoserver.service"}}
        with mock.patch.object(restore_worker.subprocess, "run") as run, \
                mock.patch.object(restore_worker, "find_server_pids",
                                  return_value=[]):
            restore_worker.stop_server(plan)
        self.assertEqual(run.call_args[0][0],
                         ["systemctl", "stop", "mangoserver.service"])


@unittest.skipUnless(POSIX, "POSIX only")
class TestSnapshotLinuxSpecs(unittest.TestCase):
    def _manager(self, root):
        code = root / "server"
        (code / "mangoserver").mkdir(parents=True)
        (code / "mangoserver" / "__init__.py").write_text('VERSION="1.4.3"\n')
        (code / "run_server.py").write_text("# stub\n")
        data = root / "data"
        data.mkdir()
        return SnapshotManager(str(data), code_dir=str(code),
                               root_dir=str(root), port=9443)

    def test_start_spec_prefers_sh_ignores_bat(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        mgr = self._manager(root)
        (root / "start_server.bat").write_text("@echo off\n")
        with mock.patch.dict(os.environ, {}, clear=True):
            # Chi co .bat tren Linux: khong duoc chon bat -> command.
            self.assertEqual(mgr._start_spec()["mode"], "command")
            (root / "start_server.sh").write_text("#!/bin/sh\n")
            spec = mgr._start_spec()
            self.assertEqual(spec["mode"], "sh")
            self.assertTrue(spec["sh"].endswith("start_server.sh"))
            self.assertEqual(mgr._stop_spec(), {"mode": "cmdline"})

    def test_systemd_specs_from_env(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        mgr = self._manager(root)
        (root / "start_server.sh").write_text("#!/bin/sh\n")
        env = {"MANGO_SERVER_SYSTEMD_UNIT": "mangoserver.service"}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(mgr._start_spec(),
                             {"mode": "systemd",
                              "unit": "mangoserver.service"})
            self.assertEqual(mgr._stop_spec(),
                             {"mode": "systemd",
                              "unit": "mangoserver.service"})
        # start_mode=command (staging/test) ep command ke ca co env.
        mgr2 = SnapshotManager(str(root / "data"),
                               code_dir=str(root / "server"),
                               root_dir=str(root), start_mode="command")
        with mock.patch.dict(os.environ, env):
            self.assertEqual(mgr2._start_spec()["mode"], "command")

    def test_create_snapshot_preserves_modes_and_platform(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        code = root / "server"
        shutil.copytree(REPO / "server", code,
                        ignore=shutil.ignore_patterns("__pycache__"))
        data = root / "data"
        data.mkdir()
        app = build_app(str(data), snapshot_code_dir=str(code),
                        snapshot_root_dir=str(root),
                        snapshot_start_mode="command")
        app.state.auth.set_admin_password("test-admin-password")
        key = data / "signing_key.pem"
        app.state.signer.public_key_pem()  # tao khoa 0600
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
        sh = root / "start_server.sh"
        sh.write_text("#!/bin/sh\n")
        os.chmod(sh, 0o755)
        created = app.state.snapshots.create(name="linux",
                                             snapshot_id="linux-test")
        snap = root / "snapshots" / "linux-test"
        self.assertTrue(created["valid"])
        self.assertEqual(
            stat.S_IMODE((snap / "data" / "signing_key.pem").stat().st_mode),
            0o600)
        self.assertEqual(
            stat.S_IMODE((snap / "root" / "start_server.sh").stat().st_mode),
            0o755)
        manifest = json.loads((snap / "manifest.json").read_text())
        self.assertEqual(manifest["platform"], sys.platform)


@unittest.skipUnless(POSIX, "POSIX only")
class TestFilePermissions(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_json_store_and_audit_and_backup_0600(self):
        store = JsonStore(str(self.root / "auth.json"), {"a": 1})
        store.save()
        self.assertEqual(
            stat.S_IMODE((self.root / "auth.json").stat().st_mode), 0o600)
        audit = AuditLog(str(self.root / "audit.jsonl"))
        audit.append("test", ok=True)
        self.assertEqual(
            stat.S_IMODE((self.root / "audit.jsonl").stat().st_mode), 0o600)
        backup = backup_data_file(self.root / "auth.json")
        self.assertIsNotNone(backup)
        self.assertEqual(stat.S_IMODE(Path(backup).stat().st_mode), 0o600)

    def test_signer_key_created_0600_and_loose_key_tightened(self):
        key = self.root / "signing_key.pem"
        PackageSigner(str(key)).public_key_pem()
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
        os.chmod(key, 0o644)
        PackageSigner(str(key)).public_key_pem()
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)

    def test_data_dir_created_0700(self):
        data = self.root / "fresh-data"
        build_app(str(data))
        self.assertEqual(stat.S_IMODE(data.stat().st_mode), 0o700)


class TestDownloadsAndInstallersLinux(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.app = build_app(self.tmp)
        self.app.state.auth.set_admin_password("test-admin-password")
        self.client = TestClient(self.app)
        r = self.client.post("/api/login",
                             json={"password": "test-admin-password"})
        self.assertEqual(r.status_code, 200)
        self.csrf = r.json().get("csrf_token") or \
            self.client.cookies.get("ms_csrf")

    def _post_file(self, url, filename, data=b"x", **fields):
        return self.client.post(
            url, data=fields,
            files={"file": (filename, data)},
            headers={"X-CSRF-Token": self.csrf or ""})

    def test_installer_linux_extensions_and_kinds(self):
        r = self._post_file("/api/installers",
                            "MangoServer-1.4.3-linux.tar.gz",
                            kind="server", note="linux")
        self.assertEqual(r.status_code, 200, r.text)
        r = self._post_file("/api/installers", "install_server.sh",
                            kind="client-linux")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["installer"]["kind"], "client-linux")
        r = self._post_file("/api/installers", "evil.msi", kind="server")
        self.assertEqual(r.status_code, 400)

    def test_downloads_split_by_platform(self):
        pkgs = self.app.state.packages
        for version, filename in (
                ("2.3.3", "MangoClient-2.3.3.zip"),
                ("2.3.1-linux", "MangoClient-2.3.1-linux.zip"),
                ("2.3.0-macos", "MangoClient-2.3.0-macos.zip")):
            pkgs.add({"version": version, "filename": filename,
                      "sha256": "0" * 64, "size": 1,
                      "requires_restart": False, "created_at": 1,
                      "note": "", "signature": ""})
        r = self.client.get("/api/downloads")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["windows_package"]["version"], "2.3.3")
        self.assertEqual(body["linux_package"]["version"], "2.3.1-linux")
        self.assertEqual(body["macos_package"]["version"], "2.3.0-macos")


class TestLinuxSetupFiles(unittest.TestCase):
    def test_setup_scripts_exist_lf_and_unit(self):
        linux = REPO / "server-setup" / "linux"
        for name in ("install_server.sh", "uninstall_server.sh",
                     "build_server_linux.sh", "start_server.sh",
                     "stop_server.sh", "mangoserver.service",
                     "README-linux.md"):
            path = linux / name
            self.assertTrue(path.is_file(), name)
            self.assertNotIn(b"\r\n", path.read_bytes(), name)
        unit = (linux / "mangoserver.service").read_text()
        self.assertIn("KillMode=process", unit)
        self.assertIn("MANGO_SERVER_SYSTEMD_UNIT=mangoserver.service", unit)
        self.assertIn("Restart=on-failure", unit)
        installer = (linux / "install_server.sh").read_text()
        self.assertIn("49-mangoserver.rules", installer)
        self.assertIn("chmod 700", installer)
        self.assertTrue((REPO / "server" / "start_server.sh").is_file())

    def test_init_server_no_hardcoded_windows_path(self):
        text = (REPO / "server" / "init_server.py").read_text()
        self.assertNotIn('DATA = r"C:', text)
        self.assertIn("MANGO_DATA_DIR", text)
        self.assertIn("--data-dir", text)


if __name__ == "__main__":
    unittest.main()
