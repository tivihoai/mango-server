"""Test 1.1 — Kho gói + nâng cấp (§4.1, §4.2, §4.4, §4.5).

PackageStore + compare_versions; API upload/list/download/delete gói;
POST /api/machines/{id}/upgrade; POST /api/machines/{id}/restart.
"""
import asyncio
import hashlib
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))

from starlette.testclient import TestClient

from mangoserver.app import build_app
from mangoserver.mcp_endpoint import apply_upgrade_target
from mangoserver.packages import (PackageStore, compare_versions,
                                  is_integrated_stack, machine_platform,
                                  package_platform)
from mangoserver.registry import Registry
from mangoserver.store import JsonStore

FAKE_ZIP = b"PK\x03\x04FAKE-ZIP-CONTENT-1.1.0"


def _client():
    tmp = tempfile.mkdtemp()
    app = build_app(tmp)
    app.state.auth.set_admin_password("test-admin-password")
    return TestClient(app), app


def _packages(tmp=None):
    tmp = tmp or tempfile.mkdtemp()
    store = JsonStore(os.path.join(tmp, "packages.json"), {"packages": {}})
    return PackageStore(store, os.path.join(tmp, "packages"))


def _upload(client, version, data=FAKE_ZIP, filename=None, **extra):
    filename = filename or f"client-{version}.zip"
    fields = {"version": version, "requires_restart": "false",
              "note": extra.pop("note", "test")}
    fields.update(extra)
    return client.post("/api/packages",
                       files={"file": (filename, data, "application/zip")},
                       data=fields)


def _enroll_request(client, name="may-01"):
    # 1.2.2: enroll bang ma dang ky (duong enroll URL khong can ma da xoa).
    r = client.post("/api/enrollment", json={"label": name})
    assert r.status_code == 200, r.text[:200]
    token = r.json()["token"]
    r = client.post("/api/enroll", json={"enrollment_token": token,
                                         "machine_name": name})
    assert r.status_code == 200, r.text[:200]
    return r.json()["machine_id"], r.json()["secret"]


class TestCompareVersions(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(compare_versions("1.1.0", "1.0.0"), 1)
        self.assertEqual(compare_versions("1.0.0", "1.1.0"), -1)
        self.assertEqual(compare_versions("1.1.0", "1.1.0"), 0)
        self.assertEqual(compare_versions("1.1", "1.1.0"), 0)
        self.assertEqual(compare_versions("1.10.0", "1.9.9"), 1)
        self.assertEqual(compare_versions("2.0", "10.0"), -1)
        self.assertEqual(compare_versions("abc", "1.0"), -1)
        self.assertEqual(compare_versions("", "0.0.0"), 0)
        self.assertEqual(compare_versions("1.1.0", ""), 1)
        # 1.4.1: hau to nen tang khong lam mat so patch
        self.assertEqual(compare_versions("2.3.1-linux", "2.3.0"), 1)
        self.assertEqual(compare_versions("2.3.0-linux", "2.3.0"), 0)
        self.assertEqual(compare_versions("2.2.3-linux", "2.2.3"), 0)


class TestPackageStore(unittest.TestCase):
    def _record(self, version):
        return {"version": version, "filename": f"client-{version}.zip",
                "sha256": "abc", "size": 10, "requires_restart": False,
                "created_at": 1, "note": ""}

    def test_add_list_get_latest(self):
        store = _packages()
        store.add(self._record("1.0.0"))
        store.add(self._record("1.10.0"))
        store.add(self._record("1.2.0"))
        self.assertEqual([r["version"] for r in store.list()],
                         ["1.0.0", "1.2.0", "1.10.0"])
        self.assertEqual(store.get("1.2.0")["filename"], "client-1.2.0.zip")
        self.assertIsNone(store.get("9.9.9"))
        self.assertEqual(store.latest()["version"], "1.10.0")
        self.assertEqual(store.latest_newer_than("1.2.0")["version"], "1.10.0")
        self.assertEqual(store.latest_newer_than("1.10.0"), None)
        self.assertEqual(store.latest_newer_than("0.9.0")["version"], "1.10.0")

    def test_delete(self):
        tmp = tempfile.mkdtemp()
        store = _packages(tmp)
        pkg_dir = os.path.join(tmp, "packages")
        os.makedirs(pkg_dir, exist_ok=True)
        open(os.path.join(pkg_dir, "client-1.0.0.zip"), "wb").write(b"x")
        store.add(self._record("1.0.0"))
        self.assertTrue(store.delete("1.0.0"))
        self.assertIsNone(store.get("1.0.0"))
        self.assertFalse(os.path.exists(os.path.join(pkg_dir, "client-1.0.0.zip")))
        self.assertFalse(store.delete("1.0.0"))

    def test_empty_store(self):
        store = _packages()
        self.assertEqual(store.list(), [])
        self.assertIsNone(store.latest())
        self.assertIsNone(store.latest_newer_than("1.0.0"))


class TestPackagesApi(unittest.TestCase):
    def _login(self, client):
        r = client.post("/api/login", json={"password": "test-admin-password"})
        if r.status_code == 200:
            client.headers["X-CSRF-Token"] = r.json().get("csrf_token", "")

    def test_packages_requires_login(self):
        client, _ = _client()
        self.assertEqual(client.get("/api/packages").status_code, 401)
        r = client.post("/api/packages",
                        files={"file": ("a.zip", b"x", "application/zip")},
                        data={"version": "1.0.0"})
        self.assertEqual(r.status_code, 401)

    def test_upload_list_download_delete(self):
        client, app = _client()
        self._login(client)
        r = _upload(client, "1.1.0")
        self.assertEqual(r.status_code, 200, r.text[:300])
        pkg = r.json()["package"]
        self.assertEqual(pkg["version"], "1.1.0")
        self.assertEqual(pkg["sha256"], hashlib.sha256(FAKE_ZIP).hexdigest())
        self.assertEqual(pkg["size"], len(FAKE_ZIP))
        self.assertEqual(pkg["filename"], "client-1.1.0.zip")
        r = client.get("/api/packages")
        self.assertEqual([p["version"] for p in r.json()["packages"]], ["1.1.0"])
        # Download bằng credential máy (không cần session dashboard).
        mid, secret = _enroll_request(client)
        r = client.get("/api/packages/1.1.0/download",
                       headers={"Authorization": f"Bearer {mid}.{secret}"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, FAKE_ZIP)
        self.assertIn("application/zip", r.headers["content-type"])
        # Sai secret / không auth / gói không có.
        r = client.get("/api/packages/1.1.0/download",
                       headers={"Authorization": f"Bearer {mid}.sai"})
        self.assertEqual(r.status_code, 401)
        r = client.get("/api/packages/1.1.0/download")
        self.assertEqual(r.status_code, 401)
        r = client.get("/api/packages/9.9.9/download",
                       headers={"Authorization": f"Bearer {mid}.{secret}"})
        self.assertEqual(r.status_code, 404)
        # Audit ghi download nhưng không ghi secret.
        audit_raw = open(app.state.audit.path, encoding="utf-8").read()
        self.assertIn("package.download", audit_raw)
        self.assertNotIn(secret, audit_raw)
        # Xóa gói.
        r = client.delete("/api/packages/1.1.0")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(client.get("/api/packages").json()["packages"], [])
        r = client.delete("/api/packages/1.1.0")
        self.assertEqual(r.status_code, 404)

    def test_upload_rejects_bad_filename(self):
        client, _ = _client()
        self._login(client)
        r = _upload(client, "1.1.0", filename="../evil.zip")
        self.assertEqual(r.status_code, 400)
        r = _upload(client, "1.1.0", filename="sub/dir.zip")
        self.assertEqual(r.status_code, 400)
        r = _upload(client, "1.1.0", filename="pkg.txt")
        self.assertEqual(r.status_code, 400)
        r = client.post("/api/packages",
                        files={"file": ("a.zip", b"x", "application/zip")},
                        data={})
        self.assertEqual(r.status_code, 400)

    def test_delete_blocked_when_target_version(self):
        client, app = _client()
        self._login(client)
        _upload(client, "1.1.0")
        mid, _ = _enroll_request(client)
        app.state.registry.set_target_version(mid, "1.1.0")
        r = client.delete("/api/packages/1.1.0")
        self.assertEqual(r.status_code, 409)
        app.state.registry.set_target_version(mid, None)
        r = client.delete("/api/packages/1.1.0")
        self.assertEqual(r.status_code, 200)


class TestUpgradeApi(unittest.TestCase):
    def _login(self, client):
        r = client.post("/api/login", json={"password": "test-admin-password"})
        if r.status_code == 200:
            client.headers["X-CSRF-Token"] = r.json().get("csrf_token", "")

    def test_upgrade_requires_login_and_machine(self):
        client, _ = _client()
        r = client.post("/api/machines/mango_khong-co/upgrade", json={})
        self.assertEqual(r.status_code, 401)
        self._login(client)
        # Chua xac nhan tay -> 400.
        r = client.post("/api/machines/mango_khong-co/upgrade", json={})
        self.assertEqual(r.status_code, 400)
        self.assertIn("confirm", r.text)
        r = client.post("/api/machines/mango_khong-co/upgrade",
                        json={"confirm": True})
        self.assertEqual(r.status_code, 404)

    def test_upgrade_no_packages(self):
        client, _ = _client()
        self._login(client)
        mid, _ = _enroll_request(client)
        r = client.post(f"/api/machines/{mid}/upgrade", json={"confirm": True})
        self.assertEqual(r.status_code, 400)
        self.assertIn("NO_PACKAGES", r.text)

    def test_upgrade_default_latest_and_explicit(self):
        client, app = _client()
        self._login(client)
        _upload(client, "1.0.0", data=b"zip-100")
        _upload(client, "1.1.0")
        mid, _ = _enroll_request(client)
        # Mặc định = gói mới nhất, máy offline nên sent=false.
        r = client.post(f"/api/machines/{mid}/upgrade", json={"confirm": True})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["target_version"], "1.1.0")
        self.assertFalse(r.json()["sent"])
        self.assertEqual(app.state.registry.get(mid)["target_version"], "1.1.0")
        # Chỉ định bản cũ hơn vẫn được.
        r = client.post(f"/api/machines/{mid}/upgrade",
                        json={"target_version": "1.0.0", "confirm": True})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["target_version"], "1.0.0")
        # Bản không có trong kho -> 404.
        r = client.post(f"/api/machines/{mid}/upgrade",
                        json={"target_version": "9.9.9", "confirm": True})
        self.assertEqual(r.status_code, 404)


class TestRestartApi(unittest.TestCase):
    def _login(self, client):
        r = client.post("/api/login", json={"password": "test-admin-password"})
        if r.status_code == 200:
            client.headers["X-CSRF-Token"] = r.json().get("csrf_token", "")

    def test_restart_validation(self):
        client, _ = _client()
        self._login(client)
        mid, _ = _enroll_request(client)
        for bad in (-1, 3601, "abc"):
            r = client.post(f"/api/machines/{mid}/restart",
                            json={"delay_seconds": bad})
            self.assertEqual(r.status_code, 400, f"delay={bad!r}")
        r = client.post("/api/machines/mango_khong-co/restart",
                        json={"delay_seconds": 60})
        self.assertEqual(r.status_code, 404)

    def test_restart_offline_sent_false(self):
        client, _ = _client()
        self._login(client)
        mid, _ = _enroll_request(client)
        r = client.post(f"/api/machines/{mid}/restart", json={})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])
        self.assertFalse(r.json()["sent"])  # máy chưa nối WS
        r = client.post(f"/api/machines/{mid}/restart",
                        json={"delay_seconds": 0})
        self.assertEqual(r.status_code, 200)


class TestPlatformHelpers(unittest.TestCase):
    """1.4.2 platform guard: package_platform / machine_platform /
    is_integrated_stack (sự cố PCA: gói Linux xuống máy Windows)."""

    def test_package_platform(self):
        self.assertEqual(package_platform("2.3.0"), "windows")
        self.assertEqual(package_platform("2.3.0", "client-2.3.0.zip"),
                         "windows")
        self.assertEqual(package_platform("2.3.0-linux"), "linux")
        self.assertEqual(package_platform("2.3.0-macos"), "macos")
        self.assertEqual(package_platform("2.3.0", "MangoClient-macos.zip"),
                         "macos")
        self.assertEqual(package_platform("1.1.9", "MangoClient.apk"),
                         "android")
        self.assertEqual(package_platform("1.1.9-android"), "android")
        self.assertEqual(package_platform("0.15.0-pca3"), "engine")
        self.assertEqual(package_platform("0.15.0-admin1"), "engine")
        self.assertEqual(package_platform("0.15.0", "engine-deploy.zip"),
                         "engine")
        self.assertEqual(package_platform({"version": "2.3.1-linux",
                                           "filename": "client.zip"}),
                         "linux")
        self.assertEqual(package_platform(""), "unknown")

    def test_machine_platform_explicit_and_inferred(self):
        # Field tường minh thắng mọi suy luận.
        self.assertEqual(machine_platform({"platform": "linux",
                                           "reported_tools": ["powershell"]}),
                         "linux")
        self.assertEqual(machine_platform({"os": "Darwin"}), "macos")
        self.assertEqual(machine_platform({"os": "Windows 11"}), "windows")
        self.assertEqual(machine_platform({"platform": "android"}),
                         "android")
        # Suy từ tool/tên/engine.
        self.assertEqual(machine_platform(
            {"reported_tools": ["powershell", "desktop_click"]}), "windows")
        self.assertEqual(machine_platform({"version": "0.14.2"}), "windows")
        self.assertEqual(machine_platform({"version": "0.15.0"}), "windows")
        self.assertEqual(machine_platform(
            {"name": "admins-MacBook-Pro.local",
             "reported_tools": ["desktop_click", "registry_get"]}), "macos")
        # Tên Mac thắng cả khi máy duyệt Full báo lại scope có powershell.
        self.assertEqual(machine_platform(
            {"name": "admins-MacBook-Pro.local",
             "reported_tools": ["powershell", "desktop_click",
                                "registry_get"]}), "macos")
        self.assertEqual(machine_platform(
            {"name": "may-mac",
             "reported_tools": ["desktop_click", "registry_get",
                                "screenshot"]}), "macos")
        self.assertEqual(machine_platform(
            {"name": "mikssh2",
             "reported_tools": ["screenshot", "run_command"]}), "linux")
        self.assertEqual(machine_platform(
            {"client_version": "2.3.0-linux"}), "linux")
        self.assertEqual(machine_platform(
            {"reported_tools": ["android_screenshot"]}), "android")
        # Không dấu hiệu -> windows (mặc định đội máy, chỉ nhận gói
        # Windows nên không lặp lại sự cố đẩy gói Linux).
        self.assertEqual(machine_platform({"name": "may-01"}), "windows")
        self.assertEqual(machine_platform(None), "windows")

    def test_is_integrated_stack(self):
        self.assertTrue(is_integrated_stack({"version": "0.15.0"}))
        self.assertTrue(is_integrated_stack({"version": "0.15.2"}))
        self.assertFalse(is_integrated_stack({"version": "0.14.2"}))
        self.assertFalse(is_integrated_stack({"client_version": "2.2.1"}))
        self.assertFalse(is_integrated_stack({}))
        self.assertFalse(is_integrated_stack(None))


class _FakeHub:
    def __init__(self):
        self.sent = []

    async def send_upgrade_available(self, machine_id, version, sha256,
                                     size, requires_restart, signature=""):
        self.sent.append((machine_id, version))
        self.signatures = getattr(self, "signatures", [])
        self.signatures.append(signature)
        return True


def _guard_fixture():
    """Registry + kho gói như lúc sự cố: 2.3.0 / 2.3.0-macos /
    2.3.0-linux bằng số, cộng bản Linux/Android/engine cao hơn để
    chứng minh lựa chọn mặc định lọc đúng nền tảng."""
    tmp = tempfile.mkdtemp()
    registry = Registry(JsonStore(os.path.join(tmp, "registry.json"),
                                  {"machines": {}}))
    packages = _packages(tmp)
    for version, filename in [
            ("2.3.0", "client-2.3.0.zip"),
            ("2.3.0-macos", "client-2.3.0-macos.zip"),
            ("2.3.0-linux", "client-2.3.0-linux.zip"),
            ("2.4.0-linux", "client-2.4.0-linux.zip"),
            ("9.9.9-android", "MangoClient-9.9.9.apk"),
            ("0.15.0-pca3", "engine-0.15.0-pca3.zip")]:
        packages.add({"version": version, "filename": filename,
                      "sha256": "abc", "size": 10,
                      "requires_restart": False, "created_at": 1,
                      "note": "", "signature": "sig-" + version})
    return registry, packages, _FakeHub()


def _machine(registry, machine_id, name, version="", client_version="",
             tools=()):
    rec = registry.enroll(name=name, version=version, secret="s",
                          machine_id=machine_id)
    rec["client_version"] = client_version
    rec["reported_tools"] = list(tools)
    return rec


class TestPlatformGuardApply(unittest.TestCase):
    """apply_upgrade_target: mặc định đúng nền tảng, mismatch bị
    từ chối, integrated bị chặn, cancel vẫn chạy."""

    def _apply(self, registry, hub, packages, machine_id, target=None):
        return asyncio.run(apply_upgrade_target(
            registry, hub, packages, machine_id, target))

    def test_default_latest_per_platform(self):
        registry, packages, hub = _guard_fixture()
        _machine(registry, "mango_win", "DESKTOP-1", version="0.14.2",
                 client_version="2.2.1",
                 tools=["powershell", "desktop_click", "registry_get"])
        _machine(registry, "mango_mac", "admins-MacBook-Pro.local",
                 client_version="2.2.2",
                 tools=["desktop_click", "registry_get", "screenshot"])
        _machine(registry, "mango_linux", "mikssh2",
                 client_version="2.2.3",
                 tools=["screenshot", "run_command"])
        # Windows KHÔNG nhận 2.4.0-linux / 9.9.9-android / engine dù
        # số cao hơn — đúng sự cố PCA.
        ok, res = self._apply(registry, hub, packages, "mango_win")
        self.assertTrue(ok, res)
        self.assertEqual(res["target_version"], "2.3.0")
        self.assertEqual(registry.get("mango_win")["target_version"],
                         "2.3.0")
        ok, res = self._apply(registry, hub, packages, "mango_mac")
        self.assertTrue(ok, res)
        self.assertEqual(res["target_version"], "2.3.0-macos")
        ok, res = self._apply(registry, hub, packages, "mango_linux")
        self.assertTrue(ok, res)
        self.assertEqual(res["target_version"], "2.4.0-linux")
        self.assertEqual(hub.sent, [("mango_win", "2.3.0"),
                                    ("mango_mac", "2.3.0-macos"),
                                    ("mango_linux", "2.4.0-linux")])
        # upgrade_available phai kem chu ky Ed25519 cua goi (nhu
        # heartbeat ack), khong de rong cho goi da ky.
        self.assertEqual(hub.signatures,
                         ["sig-2.3.0", "sig-2.3.0-macos",
                          "sig-2.4.0-linux"])

    def test_explicit_mismatch_rejected_no_target(self):
        registry, packages, hub = _guard_fixture()
        _machine(registry, "mango_win", "DESKTOP-1", version="0.14.2",
                 tools=["powershell"])
        registry.set_target_version("mango_win", "2.3.0")
        for bad in ("2.3.0-linux", "2.3.0-macos", "9.9.9-android",
                    "0.15.0-pca3"):
            ok, res = self._apply(registry, hub, packages, "mango_win",
                                  bad)
            self.assertFalse(ok, bad)
            self.assertEqual(res["error"], "PLATFORM_MISMATCH", bad)
            # Target cũ giữ nguyên, không gửi gì xuống máy.
            self.assertEqual(registry.get("mango_win")["target_version"],
                             "2.3.0")
        self.assertEqual(hub.sent, [])

    def test_integrated_stack_blocked_except_cancel(self):
        registry, packages, hub = _guard_fixture()
        # PCA lúc sự cố: client 2.2.1, engine 0.15.0.
        _machine(registry, "mango_pca", "PCA", version="0.15.0",
                 client_version="2.2.1",
                 tools=["powershell", "desktop_click"])
        for target in (None, "2.3.0", "2.3.0-linux"):
            ok, res = self._apply(registry, hub, packages, "mango_pca",
                                  target)
            self.assertFalse(ok, target)
            self.assertEqual(res["error"], "INTEGRATED_STACK", target)
            self.assertIsNone(registry.get("mango_pca")["target_version"])
        self.assertEqual(hub.sent, [])
        # Cancel vẫn được phép và ghi đúng trạng thái cancelled.
        registry.set_target_version("mango_pca", "2.3.0-linux")
        registry.set_upgrade_status("mango_pca", "applying")
        ok, res = self._apply(registry, hub, packages, "mango_pca",
                              "cancel")
        self.assertTrue(ok, res)
        self.assertTrue(res["cancelled"])
        rec = registry.get("mango_pca")
        self.assertIsNone(rec["target_version"])
        self.assertEqual(rec["upgrade_status"], "cancelled")

    def test_cancel_normal_machine(self):
        registry, packages, hub = _guard_fixture()
        _machine(registry, "mango_win", "DESKTOP-1", version="0.14.2",
                 tools=["powershell"])
        ok, _ = self._apply(registry, hub, packages, "mango_win")
        self.assertTrue(ok)
        registry.set_upgrade_status("mango_win", "applying")
        ok, res = self._apply(registry, hub, packages, "mango_win",
                              "cancel")
        self.assertTrue(ok, res)
        rec = registry.get("mango_win")
        self.assertIsNone(rec["target_version"])
        self.assertEqual(rec["upgrade_status"], "cancelled")

    def test_no_package_for_platform(self):
        registry, packages, hub = _guard_fixture()
        _machine(registry, "mango_mac", "x.local",
                 tools=["desktop_click", "registry_get"])
        packages.delete("2.3.0-macos")
        ok, res = self._apply(registry, hub, packages, "mango_mac")
        self.assertFalse(ok)
        self.assertEqual(res["error"], "NO_PACKAGES")
        self.assertIn("macos", res["message"])


class TestPlatformGuardApiAndHeartbeat(unittest.TestCase):
    def _login(self, client):
        r = client.post("/api/login", json={"password": "test-admin-password"})
        if r.status_code == 200:
            client.headers["X-CSRF-Token"] = r.json().get("csrf_token", "")

    def test_dashboard_default_picks_windows_not_linux(self):
        # Tái hiện sự cố PCA qua API dashboard: kho có đủ 3 bản bằng
        # số, target trống phải ra bản Windows, không phải Linux
        # chèn sau.
        client, app = _client()
        self._login(client)
        _upload(client, "2.3.0")
        _upload(client, "2.3.0-macos")
        _upload(client, "2.3.0-linux")
        mid, _ = _enroll_request(client)
        r = client.post(f"/api/machines/{mid}/upgrade",
                        json={"confirm": True})
        self.assertEqual(r.status_code, 200, r.text[:300])
        self.assertEqual(r.json()["target_version"], "2.3.0")
        # Chỉ định gói Linux cho máy Windows -> 400 PLATFORM_MISMATCH.
        r = client.post(f"/api/machines/{mid}/upgrade",
                        json={"target_version": "2.3.0-linux",
                              "confirm": True})
        self.assertEqual(r.status_code, 400)
        self.assertIn("PLATFORM_MISMATCH", r.text)
        self.assertEqual(app.state.registry.get(mid)["target_version"],
                         "2.3.0")
        # Nút hủy: {cancel:true, confirm:true}.
        r = client.post(f"/api/machines/{mid}/upgrade",
                        json={"cancel": True, "confirm": True})
        self.assertEqual(r.status_code, 200, r.text[:300])
        self.assertTrue(r.json()["cancelled"])
        rec = app.state.registry.get(mid)
        self.assertIsNone(rec["target_version"])
        self.assertEqual(rec["upgrade_status"], "cancelled")

    def _heartbeat_ack(self, client, mid, secret, version,
                       client_version, tools):
        with client.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps({"type": "auth", "machine_id": mid,
                                     "secret": secret}))
            welcome = json.loads(ws.receive_text())
            self.assertEqual(welcome["type"], "welcome")
            ws.send_text(json.dumps(
                {"type": "heartbeat", "version": version,
                 "agent_connected": True,
                 "client_version": client_version,
                 "allowed_tools": tools}))
            return json.loads(ws.receive_text())

    def test_heartbeat_blocks_stale_wrong_platform_target(self):
        # Target cũ sai nền tảng đặt trước guard: heartbeat ack không
        # được gửi upgrade, target bị xóa + cancelled + audit.
        client, app = _client()
        self._login(client)
        _upload(client, "2.3.0-linux")
        mid, secret = _enroll_request(client)
        app.state.registry.set_target_version(mid, "2.3.0-linux")
        app.state.registry.set_upgrade_status(mid, "applying")
        ack = self._heartbeat_ack(client, mid, secret, "0.14.2",
                                  "2.2.1", ["powershell"])
        self.assertIsNone(ack["upgrade"])
        rec = app.state.registry.get(mid)
        self.assertIsNone(rec["target_version"])
        self.assertEqual(rec["upgrade_status"], "cancelled")
        audit_raw = open(app.state.audit.path, encoding="utf-8").read()
        self.assertIn("ws.upgrade_blocked", audit_raw)
        self.assertIn("PLATFORM_MISMATCH", audit_raw)

    def test_heartbeat_blocks_integrated_target(self):
        client, app = _client()
        self._login(client)
        _upload(client, "2.3.0")
        mid, secret = _enroll_request(client)
        app.state.registry.set_target_version(mid, "2.3.0")
        ack = self._heartbeat_ack(client, mid, secret, "0.15.0",
                                  "2.2.1", ["powershell"])
        self.assertIsNone(ack["upgrade"])
        rec = app.state.registry.get(mid)
        self.assertIsNone(rec["target_version"])
        self.assertEqual(rec["upgrade_status"], "cancelled")
        audit_raw = open(app.state.audit.path, encoding="utf-8").read()
        self.assertIn("INTEGRATED_STACK", audit_raw)


if __name__ == "__main__":
    unittest.main()
