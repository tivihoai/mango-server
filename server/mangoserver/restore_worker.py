#!/usr/bin/env python3
"""Worker khoi phuc snapshot Mango Server — chay NGOAI tien trinh Server.

File nay chi dung thu vien chuan va duoc copy ra thu muc goc Server
truoc khi dung Server, nen viec thay code/data trong luc khoi phuc
khong anh huong worker. Ke hoach (plan JSON) do snapshots.py ghi:

  {
    "snapshot_dir": ..., "pre_snapshot_dir": ... (co the null),
    "data_dir": ..., "code_dir": ..., "root_dir": ...,
    "health_url": "http://127.0.0.1:8443/health" (co the null),
    "expected_version": "1.3.3" (co the null),
    "health_timeout_seconds": 60,
    "stop":  {"mode": "cmdline"|"systemd"|"none", "unit": ...},
    "start": {"mode": "bat"|"sh"|"systemd"|"command"|"none",
              "bat": ..., "sh": ..., "unit": ..., "command": [...]},
    "delay_seconds": 2, "log_path": ..., "result_path": ...
  }

Trinh tu: cho delay -> dung Server (chi dung tien trinh run_server.py
co cung data_dir trong command line) -> doi thu muc data/code theo
kieu staging + rename swap (giu ban cu canh ben) -> chay lai Server
-> poll /health. Health fail thi TU DONG rollback ve ban cu (thu muc
cu con giu, hoac pre-snapshot neu thu muc cu da mat), chay lai va
kiem tra health lan nua. Ket qua ghi ra result JSON + log + audit.
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT_FILES = ("start_server.bat", "stop_server.ps1",
              "autostart-server.ps1", "restart_server.ps1",
              # Linux (ban sao o root khi chay tren Linux/systemd):
              "start_server.sh", "stop_server.sh", "restart_server.sh",
              "mangoserver.service")
# Thu muc/file khong bao gio nam trong snapshot va khong bi xoa khi
# thay data/code: snapshots nam o root, ngoai data/code.
SKIP_NAMES = {"__pycache__"}


def _log(plan, message):
    line = "%s %s" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                      message)
    try:
        log_path = plan.get("log_path")
        if log_path:
            Path(log_path).parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception:
        pass
    print(line, flush=True)


def _audit(data_dir, event, **fields):
    try:
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                 "event": event, "actor": "snapshot-restore-worker"}
        entry.update(fields)
        path = Path(data_dir) / "audit.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def check_health(health_url, expected_version=None, timeout=5):
    """True neu /health tra status ok (va dung version neu co)."""
    if not health_url:
        return True
    try:
        with urllib.request.urlopen(health_url, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return False
    if payload.get("status") != "ok":
        return False
    if expected_version and str(payload.get("version", "")) != str(expected_version):
        return False
    return True


def wait_health(plan, expected_version=None):
    health_url = plan.get("health_url")
    if not health_url:
        return True
    deadline = time.time() + float(plan.get("health_timeout_seconds", 60))
    while time.time() < deadline:
        if check_health(health_url, expected_version):
            return True
        time.sleep(1)
    return check_health(health_url, expected_version)


def _norm(path):
    # Windows: duong dan khong phan biet hoa/thuong. Linux: phan biet
    # — ha chu thuong se khop nham data_dir khac chi khac hoa/thuong.
    text = os.path.normpath(str(path))
    return text.lower() if os.name == "nt" else text


def _copy_file_mode(src, dst):
    """Copy file + giu nguyen mode (Linux): signing_key.pem 0600 va
    script .sh 0755 khong duoc thanh 0644 sau snapshot/restore."""
    shutil.copyfile(src, dst)
    if os.name != "nt":
        try:
            shutil.copymode(src, dst)
        except OSError:
            pass


def find_server_pids(data_dir):
    """PID cac tien trinh run_server.py co cung data_dir (khong dung
    nham Server khac, vd staging va live cung may)."""
    pids = []
    needle = _norm(data_dir)
    if os.name == "nt":
        script = (
            "Get-CimInstance Win32_Process | "
            "Where-Object { $_.CommandLine -like '*run_server.py*' } | "
            "ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }")
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-Command", script],
                capture_output=True, text=True, timeout=30)
            for line in out.stdout.splitlines():
                pid, _, cmdline = line.partition("\t")
                if needle in _norm(cmdline) and pid.strip().isdigit():
                    pid_int = int(pid.strip())
                    if pid_int != os.getpid():
                        pids.append(pid_int)
        except Exception:
            pass
        return pids
    proc = Path("/proc")
    if proc.is_dir():
        for entry in proc.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                raw = (entry / "cmdline").read_bytes()
            except OSError:
                continue
            cmdline = raw.replace(b"\x00", b" ").decode("utf-8", "replace")
            if "run_server.py" in cmdline and needle in _norm(cmdline):
                pid_int = int(entry.name)
                if pid_int != os.getpid():
                    pids.append(pid_int)
    return pids


def stop_server(plan):
    mode = (plan.get("stop") or {}).get("mode", "cmdline")
    if mode == "none":
        _log(plan, "stop: bo qua (mode none)")
        return []
    if mode == "systemd":
        # Server duoi systemd: phai dung qua systemctl, neu tu giet PID
        # thi Restart=on-failure bat lai ngay giua luc doi data/code.
        unit = (plan.get("stop") or {}).get("unit") or "mangoserver.service"
        _log(plan, "stop: systemctl stop %s" % unit)
        subprocess.run(["systemctl", "stop", unit],
                       capture_output=True, timeout=90)
        deadline = time.time() + 20
        while time.time() < deadline and find_server_pids(plan["data_dir"]):
            time.sleep(0.5)
        remaining = find_server_pids(plan["data_dir"])
        if remaining:
            raise RuntimeError(
                "systemctl stop xong ma Server van chay, PID: %s" % remaining)
        return []
    pids = find_server_pids(plan["data_dir"])
    for pid in pids:
        _log(plan, "stop: dung PID %d" % pid)
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           capture_output=True, timeout=30)
        else:
            try:
                os.kill(pid, 15)
            except OSError:
                pass
    deadline = time.time() + 20
    while time.time() < deadline and find_server_pids(plan["data_dir"]):
        time.sleep(0.5)
    remaining = find_server_pids(plan["data_dir"])
    if remaining and os.name != "nt":
        for pid in remaining:
            try:
                os.kill(pid, 9)
            except OSError:
                pass
        time.sleep(1)
        remaining = find_server_pids(plan["data_dir"])
    if remaining:
        raise RuntimeError("khong dung duoc Server, PID con lai: %s" % remaining)
    return pids


def start_server(plan):
    start = plan.get("start") or {}
    mode = start.get("mode", "none")
    if mode == "none":
        _log(plan, "start: bo qua (mode none)")
        return None
    if mode == "systemd":
        unit = start.get("unit") or "mangoserver.service"
        _log(plan, "start: systemctl start %s" % unit)
        subprocess.run(["systemctl", "start", unit],
                       capture_output=True, timeout=90)
        return None
    if mode == "sh":
        sh = start["sh"]
        _log(plan, "start: %s" % sh)
        proc = subprocess.Popen(
            ["/bin/sh", sh], cwd=str(Path(sh).parent),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, close_fds=True,
            start_new_session=True)
        return proc.pid
    if mode == "bat":
        bat = start["bat"]
        _log(plan, "start: %s" % bat)
        proc = subprocess.Popen(
            ["cmd.exe", "/c", bat], cwd=str(Path(bat).parent),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, close_fds=True)
        return proc.pid
    if mode == "command":
        command = [str(part) for part in start["command"]]
        _log(plan, "start: %s" % " ".join(command))
        log_file = None
        stdout = subprocess.DEVNULL
        if start.get("log_path"):
            Path(start["log_path"]).parent.mkdir(parents=True, exist_ok=True)
            log_file = open(start["log_path"], "ab")
            stdout = log_file
        proc = subprocess.Popen(
            command, cwd=start.get("cwd") or None,
            stdout=stdout, stderr=subprocess.STDOUT if log_file else subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, close_fds=True,
            start_new_session=(os.name != "nt"))
        if log_file:
            log_file.close()
        return proc.pid
    raise RuntimeError("start mode khong ho tro: %s" % mode)


def _copy_tree(src, dst):
    src = Path(src)
    dst = Path(dst)
    dst.mkdir(parents=True, exist_ok=True)
    for entry in sorted(src.rglob("*")):
        rel = entry.relative_to(src)
        if any(part in SKIP_NAMES for part in rel.parts):
            continue
        target = dst / rel
        if entry.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif entry.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            _copy_file_mode(entry, target)


def _rename_retry(src, dst, attempts=10):
    last = None
    for _ in range(attempts):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:  # Windows: file/thu muc dang bi khoa
            last = exc
            time.sleep(1)
    raise last


def _sync_tree(src, dst):
    """Dong bo src -> dst theo file: ghi de + xoa file thua o dst.
    Duong fallback khi Windows khoa rename thu muc (cwd/module cua
    tien trinh khac nam trong thu muc code)."""
    src = Path(src)
    dst = Path(dst)
    dst.mkdir(parents=True, exist_ok=True)
    wanted = set()
    for entry in sorted(src.rglob("*")):
        rel = entry.relative_to(src)
        if any(part in SKIP_NAMES for part in rel.parts):
            continue
        wanted.add(rel.as_posix())
        target = dst / rel
        if entry.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif entry.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            _copy_file_mode(entry, target)
    for entry in sorted(dst.rglob("*"), reverse=True):
        rel = entry.relative_to(dst)
        if any(part in SKIP_NAMES for part in rel.parts):
            continue
        if rel.as_posix() not in wanted:
            if entry.is_dir():
                try:
                    entry.rmdir()
                except OSError:
                    pass
            elif entry.is_file():
                try:
                    entry.unlink()
                except OSError:
                    pass


def _swap_in(plan, staged, target, old_keep):
    """Doi target bang staged: uu tien rename (giu ban cu o old_keep),
    Windows khoa rename thi copy ban cu ra old_keep roi sync de len."""
    staged = Path(staged)
    target = Path(target)
    old_keep = Path(old_keep)
    if old_keep.exists():
        shutil.rmtree(old_keep, ignore_errors=True)
    try:
        if target.exists():
            _rename_retry(target, old_keep)
        try:
            _rename_retry(staged, target)
        except Exception:
            if old_keep.exists() and not target.exists():
                _rename_retry(old_keep, target)
            raise
    except OSError as exc:
        _log(plan, "rename bi khoa (%s), chuyen sang copy-sync" % exc)
        if not target.exists() and old_keep.exists():
            _rename_retry(old_keep, target)
        if target.exists() and not old_keep.exists():
            _copy_tree(target, old_keep)
        _sync_tree(staged, target)
        shutil.rmtree(staged, ignore_errors=True)


def apply_snapshot(plan, snapshot_dir):
    """Ap dung snapshot vao data/code/root. Tra dict cac thu muc cu
    da giu lai (de rollback khi health fail)."""
    snapshot_dir = Path(snapshot_dir)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    kept = {}
    for section, target_key in (("data", "data_dir"), ("code", "code_dir")):
        src = snapshot_dir / section
        if not src.is_dir():
            raise RuntimeError("snapshot thieu thu muc %s" % section)
        target = Path(plan[target_key])
        staged = target.with_name(target.name + ".restore-staged-" + stamp)
        old_keep = target.with_name(target.name + ".restore-old-" + stamp)
        if staged.exists():
            shutil.rmtree(staged)
        _copy_tree(src, staged)
        _swap_in(plan, staged, target, old_keep)
        kept[section] = str(old_keep) if old_keep.exists() else None
        _log(plan, "apply: %s -> %s (ban cu: %s)" % (section, target, old_keep))
    root_src = snapshot_dir / "root"
    root_dir = Path(plan["root_dir"])
    root_backup = {}
    if root_src.is_dir():
        for name in ROOT_FILES:
            src_file = root_src / name
            if src_file.is_file():
                dest = root_dir / name
                if dest.exists():
                    backup = root_dir / (name + ".restore-old-" + stamp)
                    _copy_file_mode(dest, backup)
                    root_backup[name] = str(backup)
                _copy_file_mode(src_file, dest)
                _log(plan, "apply: root/%s" % name)
    kept["root_backup"] = root_backup
    kept["stamp"] = stamp
    return kept


def rollback_kept(plan, kept):
    """Quay ve ban cu da giu lai sau apply (health fail)."""
    for section, target_key in (("data", "data_dir"), ("code", "code_dir")):
        old_keep = kept.get(section)
        target = Path(plan[target_key])
        if old_keep and Path(old_keep).exists():
            failed = target.with_name(
                target.name + ".restore-failed-" + kept.get("stamp", "x"))
            if failed.exists():
                shutil.rmtree(failed, ignore_errors=True)
            try:
                if target.exists():
                    _rename_retry(target, failed)
                _rename_retry(old_keep, target)
                shutil.rmtree(failed, ignore_errors=True)
            except OSError as exc:
                _log(plan, "rollback rename bi khoa (%s), copy-sync" % exc)
                if not target.exists() and failed.exists():
                    _rename_retry(failed, target)
                _sync_tree(old_keep, target)
                shutil.rmtree(old_keep, ignore_errors=True)
                shutil.rmtree(failed, ignore_errors=True)
            _log(plan, "rollback: %s ve ban cu" % section)
    root_dir = Path(plan["root_dir"])
    for name, backup in (kept.get("root_backup") or {}).items():
        if Path(backup).exists():
            _copy_file_mode(backup, root_dir / name)


def cleanup_kept(plan, kept):
    for section in ("data", "code"):
        old_keep = kept.get(section)
        if old_keep and Path(old_keep).exists():
            shutil.rmtree(old_keep, ignore_errors=True)
    for backup in (kept.get("root_backup") or {}).values():
        try:
            Path(backup).unlink()
        except OSError:
            pass


def _write_result(plan, result):
    result_path = plan.get("result_path")
    if result_path:
        try:
            Path(result_path).parent.mkdir(parents=True, exist_ok=True)
            tmp = str(result_path) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False, indent=1)
            os.replace(tmp, result_path)
        except Exception:
            pass


def run_plan(plan):
    result = {"ok": False, "snapshot_dir": plan.get("snapshot_dir"),
              "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "auto_rollback": False}
    # Khong de cwd nam trong thu muc code/data sap doi (Windows khoa
    # rename thu muc chua cwd cua tien trinh dang song).
    try:
        os.chdir(plan.get("root_dir") or os.path.expanduser("~"))
    except OSError:
        pass
    delay = float(plan.get("delay_seconds", 0))
    if delay > 0:
        time.sleep(delay)
    _log(plan, "=== restore bat dau: %s ===" % plan.get("snapshot_dir"))
    snap_platform = plan.get("snapshot_platform")
    if snap_platform and snap_platform != sys.platform:
        _log(plan, "CANH BAO: snapshot tao tren %s, may nay la %s — "
                   "data/code dung chung duoc, script root (.bat/.ps1 "
                   "hay .sh/.service) can kiem tra lai"
                   % (snap_platform, sys.platform))
    kept = None
    try:
        stop_server(plan)
        kept = apply_snapshot(plan, plan["snapshot_dir"])
        start_server(plan)
        if wait_health(plan, plan.get("expected_version")):
            cleanup_kept(plan, kept)
            result.update(ok=True, health="ok")
            _audit(plan["data_dir"], "snapshot.restore",
                   snapshot=os.path.basename(str(plan.get("snapshot_dir"))),
                   ok=True)
            _log(plan, "=== restore xong, health ok ===")
        else:
            raise RuntimeError("health check fail sau restore")
    except Exception as exc:
        result["error"] = str(exc)
        _log(plan, "restore loi: %s — bat dau auto-rollback" % exc)
        try:
            stop_server(plan)
            if kept is not None:
                rollback_kept(plan, kept)
            elif plan.get("pre_snapshot_dir"):
                kept2 = apply_snapshot(plan, plan["pre_snapshot_dir"])
                cleanup_kept(plan, kept2)
            start_server(plan)
            healthy = wait_health(plan, plan.get("pre_expected_version"))
            result.update(auto_rollback=True,
                          health="ok" if healthy else "fail")
            _audit(plan["data_dir"], "snapshot.auto_rollback",
                   snapshot=os.path.basename(str(plan.get("snapshot_dir"))),
                   ok=healthy, error=str(exc))
            _log(plan, "=== auto-rollback xong, health=%s ===" % result["health"])
        except Exception as rollback_exc:
            result.update(auto_rollback=True, health="fail",
                          rollback_error=str(rollback_exc))
            _log(plan, "auto-rollback loi: %s" % rollback_exc)
    result["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    _write_result(plan, result)
    return result


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1:
        print("usage: restore_worker.py <plan.json>", file=sys.stderr)
        return 2
    with open(argv[0], encoding="utf-8") as f:
        plan = json.load(f)
    result = run_plan(plan)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
