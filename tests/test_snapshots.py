"""Test snapshot + rollback toan bo Server (Phase 1, ship 1.4.0).

Dung thu muc staging tam: root/server (code) + root/data, chay worker
that (stop/start mode none hoac command that) va API dashboard that.
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))

from starlette.testclient import TestClient

from mangoserver.app import build_app
from mangoserver.restore_worker import run_plan
from mangoserver.snapshots import SnapshotError, SnapshotManager

SERVER_SRC = Path(__file__).resolve().parent.parent / "server"
MACHINE_ID = "mango_0123456789ab"


def _make_staging():
    root = Path(tempfile.mkdtemp(prefix="mango-snap-test-"))
    code = root / "server"
    shutil.copytree(SERVER_SRC, code,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    data = root / "data"
    data.mkdir()
    return root, code, data


def _seed_app(root, code, data, port=18443):
    app = build_app(str(data), host="127.0.0.1", port=port,
                    snapshot_code_dir=str(code), snapshot_root_dir=str(root),
                    snapshot_start_mode="command")
    app.state.auth.set_admin_password("test-admin-password")
    _, token = app.state.auth.create_agent_token(
        "test-agent", ["*"], ["read", "control", "files", "admin"])
    secret_hash = hashlib.sha256(b"machine-secret").hexdigest()
    app.state.registry.restore({MACHINE_ID: {
        "machine_id": MACHINE_ID, "name": "PC-TEST", "status": "approved",
        "secret_sha256": secret_hash, "desired_scope": ["mango_status"],
        "scope_profile": "restricted", "client_version": "2.2.4",
        "reported_tools": ["mango_status"], "created_at": 1,
        "approved_at": 2, "reg_no": 1,
    }})
    oauth_client = app.state.oauth.create_client(
        "Gemini-test", ["*"], ["read", "control"],
        ["https://example.com/callback"])
    (data / "packages").mkdir(exist_ok=True)
    (data / "packages" / "MangoClient-2.2.4.zip").write_bytes(b"pkg-bytes")
    (data / "installers").mkdir(exist_ok=True)
    (data / "installers" / "MangoClient-Setup-2.2.4.exe").write_bytes(b"exe")
    app.state.audit.append("test.seed", ok=True)
    return app, token, oauth_client


class TestSnapshotManager(unittest.TestCase):
    def setUp(self):
        self.root, self.code, self.data = _make_staging()
        self.app, self.token, self.oauth_client = _seed_app(
            self.root, self.code, self.data)
        self.manager = self.app.state.snapshots

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_create_list_validate_export(self):
        created = self.manager.create(name="truoc 1.4.0", snapshot_id="pre140-test")
        self.assertTrue(created["valid"])
        self.assertEqual(created["counts"]["machines"], 1)
        self.assertEqual(created["counts"]["machines_approved"], 1)
        self.assertEqual(created["counts"]["agent_tokens"], 1)
        self.assertEqual(created["counts"]["oauth_clients"], 1)
        self.assertGreater(created["file_count"], 10)
        listed = self.manager.list()
        self.assertEqual([s["id"] for s in listed], ["pre140-test"])
        manifest = self.manager.validate("pre140-test")
        paths = {f["path"] for f in manifest["files"]}
        for required in ("data/registry.json", "data/auth.json",
                         "data/oauth.json", "data/audit.jsonl",
                         "data/packages/MangoClient-2.2.4.zip",
                         "data/installers/MangoClient-Setup-2.2.4.exe",
                         "code/run_server.py",
                         "code/mangoserver/snapshots.py",
                         "code/mangoserver/restore_worker.py"):
            self.assertIn(required, paths)
        zip_path = self.manager.export_zip("pre140-test")
        with zipfile.ZipFile(zip_path) as archive:
            names = set(archive.namelist())
        self.assertIn("pre140-test/manifest.json", names)
        self.assertIn("pre140-test/data/auth.json", names)

    def test_duplicate_and_bad_id_rejected(self):
        self.manager.create(name="a", snapshot_id="dup-test")
        with self.assertRaises(SnapshotError):
            self.manager.create(name="b", snapshot_id="dup-test")
        with self.assertRaises(SnapshotError):
            self.manager.create(name="c", snapshot_id="../evil")
        with self.assertRaises(SnapshotError):
            self.manager.validate("../evil")

    def test_corrupt_snapshot_rejected_fail_closed(self):
        self.manager.create(name="good", snapshot_id="corrupt-test")
        target = (self.root / "snapshots" / "corrupt-test"
                  / "data" / "registry.json")
        target.write_bytes(target.read_bytes() + b" ")
        with self.assertRaises(SnapshotError):
            self.manager.validate("corrupt-test")
        described = self.manager.describe("corrupt-test")
        self.assertFalse(described["valid"])
        # Restore bi tu choi truoc khi tao pre-snapshot / dung Server.
        with self.assertRaises(SnapshotError):
            self.manager.schedule_restore("corrupt-test",
                                          confirm_id="corrupt-test")
        ids = [s["id"] for s in self.manager.list()]
        self.assertEqual(ids, ["corrupt-test"])

    def test_extra_file_and_bad_auth_rejected(self):
        self.manager.create(name="good", snapshot_id="extra-test")
        extra = (self.root / "snapshots" / "extra-test" / "data" / "evil.json")
        extra.write_text("{}", encoding="utf-8")
        with self.assertRaises(SnapshotError):
            self.manager.validate("extra-test")
        extra.unlink()
        auth_path = (self.root / "snapshots" / "extra-test"
                     / "data" / "auth.json")
        auth = json.loads(auth_path.read_text(encoding="utf-8"))
        auth["admin_password_sha256"] = ""
        auth_path.write_text(json.dumps(auth), encoding="utf-8")
        # Hash manifest se lech truoc; sua manifest de test lop cau truc.
        manifest_path = (self.root / "snapshots" / "extra-test"
                         / "manifest.json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for item in manifest["files"]:
            if item["path"] == "data/auth.json":
                item["size"] = auth_path.stat().st_size
                item["sha256"] = hashlib.sha256(
                    auth_path.read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaises(SnapshotError):
            self.manager.validate("extra-test")

    def test_worker_restore_mutated_state(self):
        self.manager.create(name="base", snapshot_id="base-test")
        # Dot bien: xoa token, doi may, xoa package, sua code.
        token_id = self.app.state.auth.list_agent_tokens()[0]["id"]
        self.app.state.auth.delete_agent_token(token_id)
        self.app.state.registry.set_status(MACHINE_ID, "revoked")
        (self.data / "packages" / "MangoClient-2.2.4.zip").unlink()
        (self.code / "mangoserver" / "marker.txt").write_text(
            "mutated", encoding="utf-8")
        plan = self.manager.plan_restore("base-test")
        plan.update(delay_seconds=0, health_url=None,
                    stop={"mode": "none"}, start={"mode": "none"})
        result = run_plan(plan)
        self.assertTrue(result["ok"], result)
        # Doc lai tu dia nhu Server khoi dong lai.
        app2, _, _ = _seedless_app(self.root, self.code, self.data)
        self.assertEqual(len(app2.state.auth.list_agent_tokens()), 1)
        rec = app2.state.registry.get(MACHINE_ID)
        self.assertEqual(rec["status"], "approved")
        self.assertEqual(rec["desired_scope"], ["mango_status"])
        self.assertEqual(len(app2.state.oauth.list_clients()), 1)
        self.assertTrue(
            (self.data / "packages" / "MangoClient-2.2.4.zip").is_file())
        self.assertFalse((self.code / "mangoserver" / "marker.txt").exists())
        audit = (self.data / "audit.jsonl").read_text(encoding="utf-8")
        self.assertIn("snapshot.restore", audit)

    def test_worker_health_fail_auto_rollback(self):
        # Snapshot chua code hong (manifest van hop le) + data cu.
        self.manager.create(name="pre", snapshot_id="pre-test")
        (self.code / "mangoserver" / "__init__.py").write_text(
            "raise RuntimeError('broken code')\n", encoding="utf-8")
        self.manager.create(name="broken", snapshot_id="broken-test")
        # Sua code lai (trang thai truoc restore), tao pre-snapshot.
        shutil.copyfile(SERVER_SRC / "mangoserver" / "__init__.py",
                        self.code / "mangoserver" / "__init__.py")
        pre = self.manager.create(name="pre-restore", snapshot_id="pre-restore-test")
        plan = self.manager.plan_restore("broken-test",
                                         pre_snapshot_id=pre["id"])
        plan.update(
            delay_seconds=0, health_timeout_seconds=3,
            stop={"mode": "none"},
            start={"mode": "command",
                   "command": [sys.executable,
                               str(self.code / "run_server.py"), "start",
                               "--data-dir", str(self.data),
                               "--host", "127.0.0.1", "--port", "18444"],
                   "cwd": str(self.code),
                   "log_path": str(self.root / "staging-server.log")},
            health_url="http://127.0.0.1:18444/health")
        # Port cua plan phai khop start command o tren.
        result = run_plan(plan)
        self.assertFalse(result["ok"], result)
        self.assertTrue(result["auto_rollback"], result)
        self.assertEqual(result["health"], "ok", result)
        # Code da quay ve ban tot va Server dang chay (health ok);
        # dung Server staging lai bang worker stop.
        init_text = (self.code / "mangoserver" / "__init__.py").read_text(
            encoding="utf-8")
        self.assertIn("VERSION", init_text)
        from mangoserver.restore_worker import stop_server
        stop_server({"data_dir": str(self.data), "stop": {"mode": "cmdline"},
                     "log_path": str(self.root / "snapshot-restore.log")})
        audit = (self.data / "audit.jsonl").read_text(encoding="utf-8")
        self.assertIn("snapshot.auto_rollback", audit)

    def test_delete_requires_confirm(self):
        self.manager.create(name="x", snapshot_id="del-test")
        with self.assertRaises(SnapshotError):
            self.manager.delete("del-test", confirm_id="sai")
        self.assertTrue(self.manager.delete("del-test",
                                            confirm_id="del-test")["ok"])
        self.assertEqual(self.manager.list(), [])


def _seedless_app(root, code, data):
    app = build_app(str(data), host="127.0.0.1", port=18443,
                    snapshot_code_dir=str(code), snapshot_root_dir=str(root),
                    snapshot_start_mode="command")
    return app, None, None


class TestSnapshotApi(unittest.TestCase):
    def setUp(self):
        self.root, self.code, self.data = _make_staging()
        self.app, self.token, _ = _seed_app(self.root, self.code, self.data)
        self.client = TestClient(self.app)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _login(self):
        r = self.client.post("/api/login",
                             json={"password": "test-admin-password"})
        self.assertEqual(r.status_code, 200, r.text)
        return {"X-CSRF-Token": r.json()["csrf_token"]}

    def test_api_auth_csrf_create_list_restore_rejected(self):
        self.assertEqual(self.client.get("/api/snapshots").status_code, 401)
        headers = self._login()
        # Thieu CSRF -> 403.
        r = self.client.post("/api/snapshots", json={"name": "x"})
        self.assertEqual(r.status_code, 403)
        r = self.client.post("/api/snapshots", json={"name": "api-test"},
                             headers=headers)
        self.assertEqual(r.status_code, 200, r.text)
        snapshot_id = r.json()["snapshot"]["id"]
        r = self.client.get("/api/snapshots")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["snapshots"][0]["id"], snapshot_id)
        self.assertTrue(r.json()["snapshots"][0]["valid"])
        r = self.client.get("/api/snapshots/%s/export" % snapshot_id)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["content-type"], "application/zip")
        # Restore thieu confirm / sai confirm_id -> 400, khong chay worker.
        r = self.client.post("/api/snapshots/%s/restore" % snapshot_id,
                             json={}, headers=headers)
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/snapshots/%s/restore" % snapshot_id,
                             json={"confirm": True, "confirm_id": "sai"},
                             headers=headers)
        self.assertEqual(r.status_code, 400)
        self.assertFalse((self.root / ".snapshot-restore-plan.json").exists())


if __name__ == "__main__":
    unittest.main()
