"""Snapshot + rollback toan bo Mango Server (Phase 1, se ship 1.4.0).

Snapshot nam o <server_root>/snapshots/<id>/ gom:
  manifest.json  — metadata + SHA-256/size tung file
  data/          — registry/auth/oauth/packages/installers json,
                   audit.jsonl, signing_key.pem, packages/, installers/,
                   backup/ (toan bo data_dir, tru file tam)
  code/          — toan bo thu muc code Server (run_server.py,
                   mangoserver/*.py; tru __pycache__)
  root/          — start_server.bat, stop_server.ps1,
                   autostart-server.ps1, restart_server.ps1 (Windows)
                   hoac start/stop/restart_server.sh +
                   mangoserver.service (Linux), neu co

Nho vay rollback giu nguyen setup/token/client: mat khau quan tri +
agent token + enrollment token (auth.json), OAuth client/token
(oauth.json), danh sach may + scope + trang thai duyet (registry.json),
goi nang cap + file cai dat (packages/ + installers/ + json tuong ung),
khoa ky goi (signing_key.pem). Secret trong cac file nay von da o dang
hash nhu Server luu; snapshot khong in/ghi them secret nao ra log.

Nguyen tac fail-closed: snapshot chi duoc restore khi manifest dung
dinh dang, moi file khop size + SHA-256, khong file thua/thieu,
registry/auth/oauth/packages/installers JSON hop le ve cau truc, code
co run_server.py + mangoserver/__init__.py. Bat ky loi nao -> tu choi
restore, khong dung vao Server dang chay.

Restore khong chay trong tien trinh Server: API validate + tao
pre-restore snapshot + ghi plan + copy restore_worker.py ra root roi
chay detached. Worker dung Server, doi data/code bang staging+rename,
chay lai, poll /health; health fail thi tu rollback ve ban truoc
restore (xem restore_worker.py).
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

from . import VERSION
from .restore_worker import ROOT_FILES
from .server_ops import systemd_unit, validate_registry_data

FORMAT_VERSION = 1
SNAPSHOT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
REQUIRED_DATA_FILES = ("registry.json", "auth.json")
JSON_DATA_FILES = ("registry.json", "auth.json", "oauth.json",
                   "packages.json", "installers.json")
SKIP_DIR_NAMES = {"__pycache__", "snapshots"}
SKIP_SUFFIXES = (".tmp", ".restore-staged", ".pyc")


class SnapshotError(RuntimeError):
    """Loi snapshot: thong diep an toan de tra ve dashboard."""


def slugify(name, fallback="snapshot"):
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", str(name or "").strip())
    slug = slug.strip("-._")[:60]
    return slug or fallback


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def detect_code_dir(data_dir):
    """Thu muc code Server: <root>/server neu co (ban live/staging),
    nguoc lai thu muc cha cua package mangoserver (repo dev)."""
    root = Path(data_dir).resolve().parent
    candidate = root / "server"
    if (candidate / "mangoserver" / "__init__.py").is_file():
        return candidate
    return Path(__file__).resolve().parent.parent


def _iter_files(base):
    base = Path(base)
    if not base.is_dir():
        return
    for entry in sorted(base.rglob("*")):
        rel = entry.relative_to(base)
        if any(part in SKIP_DIR_NAMES for part in rel.parts):
            continue
        if entry.is_file() and not entry.name.endswith(SKIP_SUFFIXES):
            yield entry, rel


def _copy_into(src_base, dst_base, section, manifest_files, order_last=()):
    """Copy 1 cay thu muc vao snapshot; file trong order_last copy sau
    cung (JSON data copy cuoi de giam lech giua cac file khi Server
    dang chay — JsonStore ghi atomic nen tung file luon tron ven)."""
    entries = list(_iter_files(src_base))
    entries.sort(key=lambda item: item[1].name in order_last)
    for src, rel in entries:
        dest = Path(dst_base) / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        if os.name != "nt":
            # Giu mode: signing_key.pem 0600, script .sh 0755.
            try:
                shutil.copymode(src, dest)
            except OSError:
                pass
        manifest_files.append({
            "path": "%s/%s" % (section, rel.as_posix()),
            "size": dest.stat().st_size,
            "sha256": sha256_file(dest),
        })


def _read_json(path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def _validate_data_structures(snapshot_dir):
    """Kiem tra cau truc cac JSON quan trong. Tra counts dict."""
    data_dir = Path(snapshot_dir) / "data"
    counts = {}
    for name in REQUIRED_DATA_FILES:
        if not (data_dir / name).is_file():
            raise SnapshotError("snapshot thieu data/%s" % name)
    parsed = {}
    for name in JSON_DATA_FILES:
        path = data_dir / name
        if path.is_file():
            try:
                parsed[name] = _read_json(path)
            except Exception as exc:
                raise SnapshotError("data/%s khong phai JSON hop le: %s"
                                    % (name, exc))
            if not isinstance(parsed[name], dict):
                raise SnapshotError("data/%s phai la JSON object" % name)
    registry = parsed["registry.json"]
    machines = registry.get("machines", registry)
    if not isinstance(machines, dict):
        raise SnapshotError("registry.json: machines phai la object")
    if machines:
        ok, info = validate_registry_data(registry)
        if not ok:
            raise SnapshotError("registry.json khong hop le: %s" % info)
        counts["machines"] = info
    else:
        counts["machines"] = 0
    counts["machines_approved"] = sum(
        1 for rec in machines.values()
        if isinstance(rec, dict) and rec.get("status") == "approved")
    counts["machines_pending"] = sum(
        1 for rec in machines.values()
        if isinstance(rec, dict) and rec.get("status") == "pending")
    auth = parsed["auth.json"]
    if not str(auth.get("admin_password_sha256", "")).strip():
        raise SnapshotError(
            "auth.json chua co mat khau quan tri — tu choi restore "
            "de tranh khoa dashboard")
    for key in ("agent_tokens", "enrollment_tokens"):
        if key in auth and not isinstance(auth[key], list):
            raise SnapshotError("auth.json: %s phai la list" % key)
    counts["agent_tokens"] = len(auth.get("agent_tokens") or [])
    oauth = parsed.get("oauth.json") or {}
    for key in ("clients", "codes", "access_tokens", "refresh_tokens"):
        if key in oauth and not isinstance(oauth[key], list):
            raise SnapshotError("oauth.json: %s phai la list" % key)
    counts["oauth_clients"] = len(oauth.get("clients") or [])
    counts["oauth_access_tokens"] = len(oauth.get("access_tokens") or [])
    packages = (parsed.get("packages.json") or {}).get("packages") or {}
    if not isinstance(packages, dict):
        raise SnapshotError("packages.json: packages phai la object")
    counts["packages"] = len(packages)
    installers = (parsed.get("installers.json") or {}).get("installers") or {}
    if not isinstance(installers, dict):
        raise SnapshotError("installers.json: installers phai la object")
    counts["installers"] = len(installers)
    return counts


def validate_snapshot(snapshot_dir, expected_id=None):
    """Validate fail-closed 1 snapshot. Tra manifest (kem counts).
    Raise SnapshotError voi ly do cu the neu bat ky kiem tra nao fail."""
    snapshot_dir = Path(snapshot_dir)
    manifest_path = snapshot_dir / "manifest.json"
    if not manifest_path.is_file():
        raise SnapshotError("snapshot thieu manifest.json")
    try:
        manifest = _read_json(manifest_path)
    except Exception as exc:
        raise SnapshotError("manifest.json khong phai JSON hop le: %s" % exc)
    if not isinstance(manifest, dict):
        raise SnapshotError("manifest.json phai la JSON object")
    if manifest.get("format") != FORMAT_VERSION:
        raise SnapshotError("format snapshot khong ho tro: %r"
                            % manifest.get("format"))
    snapshot_id = str(manifest.get("id", ""))
    if not SNAPSHOT_ID_RE.match(snapshot_id):
        raise SnapshotError("id snapshot khong hop le: %r" % snapshot_id)
    if expected_id is not None and snapshot_id != expected_id:
        raise SnapshotError("id trong manifest (%s) khong trung thu muc (%s)"
                            % (snapshot_id, expected_id))
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise SnapshotError("manifest khong co danh sach file")
    listed = {}
    for item in files:
        if not isinstance(item, dict):
            raise SnapshotError("manifest: muc file khong hop le")
        rel = str(item.get("path", ""))
        parts = rel.split("/")
        if (not rel or rel.startswith("/") or "\\" in rel
                or any(part in ("", ".", "..") for part in parts)
                or parts[0] not in ("data", "code", "root")):
            raise SnapshotError("manifest: duong dan khong hop le: %r" % rel)
        if rel in listed:
            raise SnapshotError("manifest: file trung lap: %s" % rel)
        listed[rel] = item
        path = snapshot_dir.joinpath(*parts)
        if not path.is_file():
            raise SnapshotError("snapshot thieu file: %s" % rel)
        if path.stat().st_size != int(item.get("size", -1)):
            raise SnapshotError("size khong khop: %s" % rel)
        if sha256_file(path) != str(item.get("sha256", "")).lower():
            raise SnapshotError("SHA-256 khong khop: %s" % rel)
    on_disk = set()
    for section in ("data", "code", "root"):
        for _src, rel in _iter_files(snapshot_dir / section):
            on_disk.add("%s/%s" % (section, rel.as_posix()))
    extra = sorted(on_disk - set(listed))
    if extra:
        raise SnapshotError("snapshot co file ngoai manifest: %s"
                            % ", ".join(extra[:5]))
    missing = sorted(set(listed) - on_disk)
    if missing:
        raise SnapshotError("snapshot thieu file trong manifest: %s"
                            % ", ".join(missing[:5]))
    for required in ("code/run_server.py", "code/mangoserver/__init__.py"):
        if required not in listed:
            raise SnapshotError("snapshot thieu code bat buoc: %s" % required)
    manifest["counts"] = _validate_data_structures(snapshot_dir)
    manifest["file_count"] = len(files)
    manifest["total_bytes"] = sum(int(item["size"]) for item in files)
    return manifest


class SnapshotManager:
    """Quan ly snapshot cho 1 Server (data_dir + code_dir + root)."""

    def __init__(self, data_dir, code_dir=None, root_dir=None,
                 version=VERSION, host="127.0.0.1", port=8443,
                 audit=None, start_mode=None):
        self.data_dir = Path(data_dir).resolve()
        self.root_dir = (Path(root_dir).resolve() if root_dir
                         else self.data_dir.parent)
        self.code_dir = (Path(code_dir).resolve() if code_dir
                         else detect_code_dir(self.data_dir))
        self.snapshots_dir = self.root_dir / "snapshots"
        self.version = version
        self.host = host
        self.port = int(port)
        self.audit = audit
        # start_mode: None = tu dong (bat neu co o root, nguoc lai
        # command); "command" ep dung command (staging/test).
        self.start_mode = start_mode

    # ----- tao / liet ke -----
    def create(self, name="", snapshot_id=None, actor="admin"):
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        if snapshot_id:
            if not SNAPSHOT_ID_RE.match(str(snapshot_id)):
                raise SnapshotError("id snapshot khong hop le: %r" % snapshot_id)
            snapshot_id = str(snapshot_id)
        else:
            snapshot_id = "%s-%s" % (stamp, slugify(name))
        dest = self.snapshots_dir / snapshot_id
        if dest.exists():
            raise SnapshotError("snapshot da ton tai: %s" % snapshot_id)
        if not self.data_dir.is_dir():
            raise SnapshotError("khong thay data_dir: %s" % self.data_dir)
        if not (self.code_dir / "mangoserver" / "__init__.py").is_file():
            raise SnapshotError("khong thay code Server o: %s" % self.code_dir)
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.snapshots_dir / (".tmp-%s-%d" % (snapshot_id, os.getpid()))
        if tmp.exists():
            shutil.rmtree(tmp)
        manifest_files = []
        try:
            # Code + root truoc, data sau; JSON data copy cuoi cung.
            _copy_into(self.code_dir, tmp / "code", "code", manifest_files)
            (tmp / "root").mkdir(parents=True, exist_ok=True)
            for name_ in ROOT_FILES:
                src = self.root_dir / name_
                if src.is_file():
                    dest_file = tmp / "root" / name_
                    shutil.copyfile(src, dest_file)
                    if os.name != "nt":
                        try:
                            shutil.copymode(src, dest_file)
                        except OSError:
                            pass
                    manifest_files.append({
                        "path": "root/%s" % name_,
                        "size": dest_file.stat().st_size,
                        "sha256": sha256_file(dest_file),
                    })
            _copy_into(self.data_dir, tmp / "data", "data", manifest_files,
                       order_last=set(JSON_DATA_FILES) | {"audit.jsonl"})
            manifest = {
                "format": FORMAT_VERSION,
                "id": snapshot_id,
                "name": str(name or snapshot_id),
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "server_version": self.version,
                "platform": sys.platform,
                "data_dir": str(self.data_dir),
                "code_dir": str(self.code_dir),
                "root_dir": str(self.root_dir),
                "files": sorted(manifest_files, key=lambda item: item["path"]),
            }
            with open(tmp / "manifest.json", "w", encoding="utf-8") as f:
                json.dump(manifest, f, ensure_ascii=False, indent=1)
            # Validate ban vua tao truoc khi cong bo (fail-closed).
            validated = validate_snapshot(tmp, expected_id=snapshot_id)
            os.replace(tmp, dest)
        except Exception:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        if self.audit:
            self.audit.append("snapshot.create", actor=actor,
                              snapshot=snapshot_id,
                              file_count=validated["file_count"],
                              total_bytes=validated["total_bytes"], ok=True)
        return self.describe(snapshot_id)

    def describe(self, snapshot_id):
        path = self._snapshot_path(snapshot_id)
        manifest = _read_json(path / "manifest.json")
        result = {key: manifest.get(key) for key in
                  ("id", "name", "created_at", "server_version")}
        result["file_count"] = len(manifest.get("files") or [])
        result["total_bytes"] = sum(
            int(item.get("size", 0)) for item in manifest.get("files") or [])
        result["path"] = str(path)
        try:
            validated = validate_snapshot(path, expected_id=snapshot_id)
            result["valid"] = True
            result["counts"] = validated["counts"]
        except SnapshotError as exc:
            result["valid"] = False
            result["error"] = str(exc)
        return result

    def list(self):
        if not self.snapshots_dir.is_dir():
            return []
        out = []
        for entry in sorted(self.snapshots_dir.iterdir(), reverse=True):
            if entry.is_dir() and not entry.name.startswith("."):
                try:
                    out.append(self.describe(entry.name))
                except Exception as exc:
                    out.append({"id": entry.name, "valid": False,
                                "error": str(exc), "path": str(entry)})
        return out

    def _snapshot_path(self, snapshot_id):
        if not SNAPSHOT_ID_RE.match(str(snapshot_id or "")):
            raise SnapshotError("id snapshot khong hop le: %r" % snapshot_id)
        path = self.snapshots_dir / str(snapshot_id)
        if not path.is_dir():
            raise SnapshotError("khong thay snapshot: %s" % snapshot_id)
        return path

    def validate(self, snapshot_id):
        path = self._snapshot_path(snapshot_id)
        return validate_snapshot(path, expected_id=str(snapshot_id))

    def export_zip(self, snapshot_id):
        """Dong goi snapshot thanh .zip de tai ve (admin only o API).
        Validate truoc khi dong goi; zip nam canh snapshots/."""
        path = self._snapshot_path(snapshot_id)
        self.validate(snapshot_id)
        zip_path = self.snapshots_dir / ("%s.zip" % snapshot_id)
        tmp_zip = self.snapshots_dir / (".export-%s-%d.zip"
                                        % (snapshot_id, os.getpid()))
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED,
                             compresslevel=1) as archive:
            archive.write(path / "manifest.json",
                          "%s/manifest.json" % snapshot_id)
            for section in ("data", "code", "root"):
                for src, rel in _iter_files(path / section):
                    archive.write(src, "%s/%s/%s" % (snapshot_id, section,
                                                     rel.as_posix()))
        os.replace(tmp_zip, zip_path)
        if self.audit:
            self.audit.append("snapshot.export", actor="admin",
                              snapshot=str(snapshot_id),
                              size=zip_path.stat().st_size, ok=True)
        return zip_path

    def delete(self, snapshot_id, confirm_id):
        if str(confirm_id or "") != str(snapshot_id):
            raise SnapshotError("confirm_id khong trung id snapshot")
        path = self._snapshot_path(snapshot_id)
        shutil.rmtree(path)
        zip_path = self.snapshots_dir / ("%s.zip" % snapshot_id)
        if zip_path.exists():
            zip_path.unlink()
        if self.audit:
            self.audit.append("snapshot.delete", actor="admin",
                              snapshot=str(snapshot_id), ok=True)
        return {"ok": True, "deleted": str(snapshot_id)}

    # ----- restore (staged, ngoai tien trinh) -----
    def _systemd_unit(self):
        # start_mode="command" (staging/test) ep duong command, khong
        # dung systemd ke ca khi bien moi truong co dat.
        if self.start_mode == "command":
            return None
        return systemd_unit()

    def _stop_spec(self):
        unit = self._systemd_unit()
        if unit:
            return {"mode": "systemd", "unit": unit}
        return {"mode": "cmdline"}

    def _start_spec(self):
        unit = self._systemd_unit()
        if unit:
            return {"mode": "systemd", "unit": unit}
        if self.start_mode != "command" and os.name == "nt":
            bat = self.root_dir / "start_server.bat"
            if bat.is_file():
                return {"mode": "bat", "bat": str(bat)}
        if self.start_mode != "command" and os.name != "nt":
            sh = self.root_dir / "start_server.sh"
            if sh.is_file():
                return {"mode": "sh", "sh": str(sh)}
        return {
            "mode": "command",
            "command": [sys.executable,
                        str(self.code_dir / "run_server.py"), "start",
                        "--data-dir", str(self.data_dir),
                        "--host", self.host, "--port", str(self.port)],
            "cwd": str(self.code_dir),
            "log_path": str(self.root_dir / "server.log"),
        }

    def plan_restore(self, snapshot_id, pre_snapshot_id=None):
        path = self._snapshot_path(snapshot_id)
        manifest = self.validate(snapshot_id)
        return {
            "snapshot_dir": str(path),
            "pre_snapshot_dir": (str(self.snapshots_dir / pre_snapshot_id)
                                 if pre_snapshot_id else None),
            "data_dir": str(self.data_dir),
            "code_dir": str(self.code_dir),
            "root_dir": str(self.root_dir),
            "health_url": "http://127.0.0.1:%d/health" % self.port,
            "expected_version": manifest.get("server_version"),
            "pre_expected_version": self.version,
            "health_timeout_seconds": 60,
            "stop": self._stop_spec(),
            "snapshot_platform": manifest.get("platform"),
            "start": self._start_spec(),
            "delay_seconds": 2,
            "log_path": str(self.root_dir / "snapshot-restore.log"),
            "result_path": str(self.root_dir / "snapshot-restore-result.json"),
        }

    def schedule_restore(self, snapshot_id, confirm_id, actor="admin"):
        """Validate + pre-restore snapshot + chay worker detached.
        Tra thong tin ke hoach; Server se dung va chay lai boi worker."""
        if str(confirm_id or "") != str(snapshot_id):
            raise SnapshotError(
                "can go dung id snapshot de xac nhan restore")
        # Validate truoc khi dung vao bat cu thu gi (fail-closed).
        self.validate(snapshot_id)
        worker_src = Path(__file__).resolve().with_name("restore_worker.py")
        if not worker_src.is_file():
            raise SnapshotError("thieu restore_worker.py canh snapshots.py")
        pre = self.create(name="pre-restore-%s" % snapshot_id,
                          actor=actor)
        plan = self.plan_restore(snapshot_id, pre_snapshot_id=pre["id"])
        self.root_dir.mkdir(parents=True, exist_ok=True)
        worker_dest = self.root_dir / ".snapshot-restore-worker.py"
        shutil.copyfile(worker_src, worker_dest)
        plan_path = self.root_dir / ".snapshot-restore-plan.json"
        with open(plan_path, "w", encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False, indent=1)
        if self.audit:
            self.audit.append("snapshot.restore_scheduled", actor=actor,
                              snapshot=str(snapshot_id),
                              pre_snapshot=pre["id"], ok=True)
        proc = subprocess.Popen(
            [sys.executable, str(worker_dest), str(plan_path)],
            cwd=str(self.root_dir),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, close_fds=True,
            # Linux/systemd: worker phai song sot khi Server bi dung
            # (unit dat KillMode=process, xem server-setup/linux/).
            start_new_session=(os.name != "nt"))
        return {"ok": True, "restoring": str(snapshot_id),
                "pre_snapshot": pre["id"], "worker_pid": proc.pid,
                "result_path": plan["result_path"],
                "log_path": plan["log_path"]}
