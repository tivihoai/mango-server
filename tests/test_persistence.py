"""Test persistence P0 (1.3.0, merge live 1.2.3 + sửa vụ mất registry 04-12).

- JsonStore._load() fail-closed: file đã có mà rỗng/hỏng -> CorruptStoreError;
  chưa từng có file -> mặc định trống (lần đầu chạy).
- Auto-backup: save() sao lưu bản hiện tại tối đa 1 bản/giờ/file vào
  data/backup/; prune_backups giữ bản mới nhất mỗi giờ trong 24h +
  bản mới nhất mỗi ngày trong 7 ngày.
- restore() + validate_registry_data: từ chối file rỗng/sai, sao lưu
  registry hiện tại trước khi thay (qua API dashboard).
- ensure_reg_nos(): gán reg_no cho máy cũ chưa có, không tái dùng số đã xóa.
- enroll() gán reg_no tăng dần.
"""
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))

from starlette.testclient import TestClient

from mangoserver.app import build_app
from mangoserver.registry import Registry
from mangoserver.server_ops import validate_registry_data
from mangoserver.store import (
    CorruptStoreError, JsonStore, backup_data_file, prune_backups,
)


def _valid_rec(mid, status="approved", reg_no=1):
    return {"machine_id": mid, "name": "PC-test", "status": status,
            "secret_sha256": "a" * 64, "created_at": 1700000000,
            "reg_no": reg_no}


class TestJsonStoreFailClosed(unittest.TestCase):
    def test_missing_file_uses_default(self):
        tmp = tempfile.mkdtemp()
        store = JsonStore(os.path.join(tmp, "registry.json"),
                          {"machines": {}})
        self.assertEqual(store.data, {"machines": {}})

    def test_empty_file_raises(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "registry.json")
        open(path, "w").close()  # file ton tai nhung rong
        with self.assertRaises(CorruptStoreError) as ctx:
            JsonStore(path, {"machines": {}})
        self.assertIn("backup", str(ctx.exception))

    def test_corrupt_json_raises(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "registry.json")
        with open(path, "w") as f:
            f.write('{"machines": {"mango_abc": ')  # JSON do dang
        with self.assertRaises(CorruptStoreError) as ctx:
            JsonStore(path, {"machines": {}})
        self.assertIn("backup", str(ctx.exception))

    def test_valid_json_loads(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "registry.json")
        with open(path, "w") as f:
            json.dump({"machines": {"mango_abcdef123456":
                                    _valid_rec("mango_abcdef123456")}}, f)
        store = JsonStore(path, {"machines": {}})
        self.assertIn("mango_abcdef123456", store.data["machines"])


class TestAutoBackup(unittest.TestCase):
    def test_save_backs_up_previous_content_once_per_hour(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "registry.json")
        store = JsonStore(path, {"machines": {}})
        # Lan ghi dau: file chua ton tai -> chua co gi de sao luu.
        store.data["machines"]["mango_abcdef123456"] = \
            _valid_rec("mango_abcdef123456")
        store.save()
        backup_dir = os.path.join(tmp, "backup")
        self.assertFalse(os.path.exists(backup_dir)
                         and os.listdir(backup_dir))
        # Lan ghi thu 2: sao luu ban truoc (co 1 may), toi da 1 ban/gio.
        store.data["machines"]["mango_123456abcdef"] = \
            _valid_rec("mango_123456abcdef", reg_no=2)
        store.save()
        backups = os.listdir(backup_dir)
        self.assertEqual(len(backups), 1)
        with open(os.path.join(backup_dir, backups[0])) as f:
            saved = json.load(f)
        self.assertIn("mango_abcdef123456", saved["machines"])
        self.assertNotIn("mango_123456abcdef", saved["machines"])
        # Lan ghi thu 3 trong cung gio: khong them ban sao luu.
        store.data["machines"]["mango_fedcba654321"] = \
            _valid_rec("mango_fedcba654321", reg_no=3)
        store.save()
        self.assertEqual(len(os.listdir(backup_dir)), 1)

    def test_backup_data_file_skips_missing_and_empty(self):
        tmp = tempfile.mkdtemp()
        self.assertIsNone(backup_data_file(os.path.join(tmp, "nope.json")))
        empty = os.path.join(tmp, "empty.json")
        open(empty, "w").close()
        self.assertIsNone(backup_data_file(empty))

    def test_prune_backups_keeps_hourly_and_daily(self):
        tmp = tempfile.mkdtemp()
        backup_dir = os.path.join(tmp, "backup")
        os.makedirs(backup_dir)
        # Align to half-past the hour so relative offsets cannot cross an
        # hour boundary depending on when CI happens to run.
        now = int(time.time() // 3600) * 3600 + 1800

        def _stamp(ts):
            return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(ts))

        def _make(ts, suffix=""):
            name = f"registry.json.{_stamp(ts)}{suffix}"
            with open(os.path.join(backup_dir, name), "w") as f:
                f.write("{}")
            return name

        t1 = _make(now - 3600)          # 1h truoc: giu (gio gan nhat)
        t2 = _make(now - 7200)          # 2h truoc: giu (gio khac)
        t3 = _make(now - 25 * 3600)     # 25h truoc: giu (ngay trong 7 ngay)
        t4 = _make(now - 8 * 86400)     # 8 ngay truoc: XOA (qua 7 ngay)
        t5 = _make(now - 3600 - 600)    # cung gio voi t1, cu hon: XOA
        weird = "registry.json.note.txt"  # khong dung dinh dang: de yen
        with open(os.path.join(backup_dir, weird), "w") as f:
            f.write("ghi chu")
        prune_backups(backup_dir, "registry.json")
        remaining = set(os.listdir(backup_dir))
        self.assertIn(t1, remaining)
        self.assertIn(t2, remaining)
        self.assertIn(t3, remaining)
        self.assertNotIn(t4, remaining)
        self.assertNotIn(t5, remaining)
        self.assertIn(weird, remaining)


class TestRegistryRestore(unittest.TestCase):
    def test_validate_registry_data(self):
        ok, info = validate_registry_data({})
        self.assertFalse(ok)
        self.assertIn("rong", info)
        ok, n = validate_registry_data(
            {"mango_abcdef123456": _valid_rec("mango_abcdef123456")})
        self.assertTrue(ok)
        self.assertEqual(n, 1)
        # Dang boc {"machines": {...}} cung chap nhan.
        ok, n = validate_registry_data(
            {"machines": {"mango_abcdef123456":
                          _valid_rec("mango_abcdef123456")}})
        self.assertTrue(ok)
        bad = _valid_rec("mango_abcdef123456")
        bad["secret_sha256"] = "xyz"
        ok, info = validate_registry_data({"mango_abcdef123456": bad})
        self.assertFalse(ok)
        self.assertIn("secret_sha256", info)
        bad2 = _valid_rec("mango_abcdef123456")
        ok, info = validate_registry_data({"mango_111111aaaaaa": bad2})
        self.assertFalse(ok)
        self.assertIn("khong trung", info)
        bad3 = _valid_rec("mango_abcdef123456", status="la")
        ok, info = validate_registry_data({"mango_abcdef123456": bad3})
        self.assertFalse(ok)
        self.assertIn("status", info)

    def test_restore_replaces_and_persists(self):
        tmp = tempfile.mkdtemp()
        store = JsonStore(os.path.join(tmp, "registry.json"),
                          {"machines": {}})
        reg = Registry(store)
        reg.enroll(name="PC-cu", version="", secret="s1",
                   machine_id="mango_abcdef123456")
        self.assertEqual(len(reg.list_public()), 1)
        count = reg.restore(
            {"mango_123456abcdef": _valid_rec("mango_123456abcdef")})
        self.assertEqual(count, 1)
        self.assertIsNone(reg.get("mango_abcdef123456"))
        self.assertIsNotNone(reg.get("mango_123456abcdef"))
        # Doc lai tu dia: da ghi xuong.
        store2 = JsonStore(os.path.join(tmp, "registry.json"),
                           {"machines": {}})
        self.assertIn("mango_123456abcdef", store2.data["machines"])

    def test_restore_endpoint_backs_up_current_first(self):
        tmp = tempfile.mkdtemp()
        app = build_app(tmp)
        app.state.auth.set_admin_password("test-admin-password")
        client = TestClient(app)
        r = client.post("/api/login", json={"password": "test-admin-password"})
        self.assertEqual(r.status_code, 200)
        csrf = r.json().get("csrf_token", "")
        # Enroll 1 may hien tai de co cai ma sao luu.
        app.state.registry.enroll(name="PC-hien-tai", version="",
                                  secret="s-hien-tai",
                                  machine_id="mango_abcdef123456")
        good = json.dumps({"mango_123456abcdef":
                           _valid_rec("mango_123456abcdef")}).encode()
        r = client.post("/api/server/registry/restore",
                        files={"file": ("registry.json", good,
                                        "application/json")},
                        headers={"X-CSRF-Token": csrf})
        self.assertEqual(r.status_code, 200, r.text[:300])
        self.assertEqual(r.json()["restored_count"], 1)
        # Registry hien tai da duoc sao luu truoc khi thay.
        bak = [f for f in os.listdir(tmp)
               if f.startswith("registry.json.bak-")]
        self.assertEqual(len(bak), 1)
        with open(os.path.join(tmp, bak[0])) as f:
            old = json.load(f)
        self.assertIn("mango_abcdef123456", old["machines"])
        self.assertIsNone(app.state.registry.get("mango_abcdef123456"))
        self.assertIsNotNone(app.state.registry.get("mango_123456abcdef"))
        # File rong -> 400, registry khong doi.
        r = client.post("/api/server/registry/restore",
                        files={"file": ("registry.json", b"{}",
                                        "application/json")},
                        headers={"X-CSRF-Token": csrf})
        self.assertEqual(r.status_code, 400)
        self.assertIsNotNone(app.state.registry.get("mango_123456abcdef"))


class TestRegNo(unittest.TestCase):
    def _registry(self):
        tmp = tempfile.mkdtemp()
        store = JsonStore(os.path.join(tmp, "registry.json"),
                          {"machines": {}})
        return Registry(store)

    def test_enroll_assigns_incremental_reg_no(self):
        reg = self._registry()
        r1 = reg.enroll(name="PC-1", version="", secret="s1",
                        machine_id="mango_abcdef123456")
        r2 = reg.enroll(name="PC-2", version="", secret="s2",
                        machine_id="mango_123456abcdef")
        self.assertEqual(r1["reg_no"], 1)
        self.assertEqual(r2["reg_no"], 2)

    def test_next_reg_no_never_reuses_deleted(self):
        reg = self._registry()
        reg.enroll(name="PC-1", version="", secret="s1",
                   machine_id="mango_abcdef123456")
        reg.enroll(name="PC-2", version="", secret="s2",
                   machine_id="mango_123456abcdef")
        reg.delete("mango_123456abcdef")
        r3 = reg.enroll(name="PC-3", version="", secret="s3",
                        machine_id="mango_fedcba654321")
        self.assertEqual(r3["reg_no"], 3)

    def test_ensure_reg_nos_fills_missing_in_order(self):
        reg = self._registry()
        # Gia lap du lieu cu (truoc 1.2.3): chua co reg_no.
        m1 = reg.enroll(name="PC-1", version="", secret="s1",
                        machine_id="mango_abcdef123456")
        m2 = reg.enroll(name="PC-2", version="", secret="s2",
                        machine_id="mango_123456abcdef")
        del reg.store.data["machines"]["mango_abcdef123456"]["reg_no"]
        del reg.store.data["machines"]["mango_123456abcdef"]["reg_no"]
        # Đặt created_at khác nhau để kiểm thứ tự gán theo thời gian đăng ký.
        reg.store.data["machines"]["mango_abcdef123456"]["created_at"] = 1000
        reg.store.data["machines"]["mango_123456abcdef"]["created_at"] = 2000
        # Them 1 may co reg_no lon san (vd tu live): so moi noi tiep tu 10.
        m3 = reg.enroll(name="PC-3", version="", secret="s3",
                        machine_id="mango_fedcba654321")
        reg.store.data["machines"]["mango_fedcba654321"]["reg_no"] = 10
        fixed = reg.ensure_reg_nos()
        self.assertEqual(fixed, 2)
        self.assertEqual(
            reg.get("mango_abcdef123456")["reg_no"], 11)
        self.assertEqual(
            reg.get("mango_123456abcdef")["reg_no"], 12)
        self.assertEqual(reg.get("mango_fedcba654321")["reg_no"], 10)
        # Chay lai: khong con gi de gan.
        self.assertEqual(reg.ensure_reg_nos(), 0)


if __name__ == "__main__":
    unittest.main()
