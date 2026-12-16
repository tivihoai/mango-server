#!/usr/bin/env python3
"""Chay Mango Client 2.0 (gop sau): 1 chuong trinh duy nhat, engine goi
truc tiep trong process — khong con MangoMCP Core/Agent rieng, khong
con goi HTTP qua localhost:8766, khong con MANGO_LOCAL_BEARER.

Su dung (tren may Windows, Python portable):
  python run_client.py --config C:\MangoClient\server-client.json
  # Ghi de dia chi Server bang URL (phuc vu bo cai):
  python run_client.py --config ... --server-url https://your-server.example.com:8443
  # Enroll lan dau (2.2.2: KHONG can ma dang ky — may tu enroll,
  # hien pending tren dashboard cho Quan tri vien duyet):
  python run_client.py --config C:\MangoClient\server-client.json
  # Tuy chon tuong thich Server cu con yeu cau ma:
  python run_client.py --config ... --enroll-token <ma-dang-ky>

Enroll 2.2.2: KHONG can ma dang ky. May chua co danh tinh (khong co
machine_id + secret hop le) tu enroll len Server, o trang thai pending
— Quan tri vien duyet tren dashboard thi may moi noi duoc, chua duyet
thi client van chay va cho. Cai de len config cu: neu machine_id +
secret con hop le thi giu nguyen danh tinh (may da duyet van noi tiep);
neu config co nhung danh tinh thieu/hong thi xoa enrollment_token cu
con sot + danh tinh do dang roi enroll moi (pending). --enroll-token /
MANGO_ENROLL_TOKEN van duoc nhan (tuy chon, tuong thich Server cu) va
chi gui kem khi co gia tri.
Nhan Ctrl+C de dung.
"""
import argparse
import asyncio
import json
import os
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mangoclient import VERSION as CLIENT_VERSION
from mangoclient.agent import ServerLink, enroll, log
from mangoclient.config import ClientConfig
from mangoengine.config import Config as EngineConfig
from mangoengine.direct_engine import DirectEngine


def apply_server_url(cfg, url: str):
    """Ghi de server_host/server_port/use_tls tu URL (vd
    https://host:port). Khong co cong trong URL thi giu cong cu."""
    parsed = urllib.parse.urlparse(url)
    if not parsed.scheme or not parsed.hostname:
        raise ValueError(f"URL Server khong hop le: {url}")
    cfg.data["server_host"] = parsed.hostname
    if parsed.port:
        cfg.data["server_port"] = parsed.port
    cfg.data["use_tls"] = parsed.scheme == "https"
    cfg.save()
    return cfg


def _local_mcp_version(local):
    """Doc ban engine local (best-effort) de gui kem khi enroll."""
    try:
        status = local.call_tool("mango_status", {})
        text = status.get("content", [{}])[0].get("text", "{}")
        return str(json.loads(text).get("version", ""))
    except Exception:
        return ""


def main() -> int:
    parser = argparse.ArgumentParser(description=f"Mango Client {CLIENT_VERSION}")
    parser.add_argument("--config", required=True,
                        help="Duong dan server-client.json")
    parser.add_argument("--enroll-token", default="",
                        help="Ma dang ky (TUY CHON, tuong thich Server cu; 2.2.2 enroll khong can ma)")
    parser.add_argument("--machine-name", default="",
                        help="Ten may (mac dinh: ten may Windows)")
    parser.add_argument("--server-url", default="",
                        help="URL Server dang https://host:port (ghi de server_host/port/use_tls)")
    parser.add_argument("--log-file", default="",
                        help="Ghi log ra file nay thay vi stdout (de chay an bang pythonw.exe "
                             "khong cua so van co log; mac dinh: client.log canh file config)")
    args = parser.parse_args()

    # 2.1: chay an bang pythonw.exe (Task SYSTEM, khong cua so) thi stdout
    # khong co noi den — chuyen huong ra file log ngay tu dau.
    if args.log_file:
        log_path = Path(args.log_file)
    else:
        log_path = Path(args.config).resolve().parent / "client.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        _log_fh = open(log_path, "a", encoding="utf-8", buffering=1)
        sys.stdout = _log_fh
        sys.stderr = _log_fh
    except Exception as exc:
        print(f"Canh bao: khong mo duoc file log {log_path} ({exc}).")

    cfg = ClientConfig(args.config)
    if args.server_url:
        try:
            apply_server_url(cfg, args.server_url)
        except ValueError as exc:
            print(f"{exc}")
            return 1
    if not cfg.data.get("machine_name") and args.machine_name:
        cfg.data["machine_name"] = args.machine_name
    if not cfg.data.get("machine_name"):
        cfg.data["machine_name"] = os.environ.get("COMPUTERNAME", "PC")
        cfg.save()

    # Client 2.0: engine chay trong cung process, khong can Bearer local.
    # Engine Config doc cung file server-client.json (1 file duy nhat).
    engine_cfg = EngineConfig.load_from(args.config)
    # 2.2.1: migrate mat khau Windows plaintext cu sang DPAPI (Windows).
    try:
        from mangoengine import users as _users_mod
        _user_list = engine_cfg.data.get("users", []) or []
        if _users_mod.migrate_passwords(_user_list):
            engine_cfg.save()
            print("Da ma hoa mat khau Windows da luu bang DPAPI.")
    except Exception as exc:
        print(f"Canh bao: khong migrate duoc mat khau Windows sang DPAPI ({exc}).")
    local = DirectEngine(engine_cfg)
    try:
        local.initialize()
    except Exception as exc:
        print(f"Canh bao: khong khoi dong duoc engine ({exc}).")
    # 2.2.2: danh tinh hop le = co machine_id + secret giai ma duoc.
    # Secret DPAPI hong/khong giai duoc (copy config tu may khac, doi
    # tai khoan chay) coi nhu khong co danh tinh -> enroll moi.
    try:
        _enrolled = cfg.enrolled
    except Exception as exc:
        print(f"Danh tinh may cu khong dung duoc ({exc}) — enroll moi.")
        _enrolled = False
    if _enrolled:
        # Cai de tren may da duyet: giu nguyen machine_id + secret.
        # Chi don enrollment_token cu con sot (khong dung nua).
        if cfg.data.pop("enrollment_token", None) is not None:
            cfg.save()
            print("Da xoa enrollment_token cu con sot; giu nguyen danh "
                  "tinh may da enroll.")
    else:
        # Chua co / danh tinh thieu-hong: xoa enrollment_token cu con
        # sot + danh tinh do dang, roi tu enroll KHONG CAN MA (pending
        # cho duyet). --enroll-token / MANGO_ENROLL_TOKEN chi gui kem
        # khi co gia tri (tuong thich Server cu con yeu cau ma).
        _stale = cfg.data.pop("enrollment_token", None) is not None
        if cfg.data.get("machine_id") or cfg.data.get("machine_secret"):
            print("Config co danh tinh thieu/hong — xoa de enroll moi.")
            cfg.data["machine_id"] = ""
            cfg.data["machine_secret"] = ""
            cfg.data["secret_created_at"] = 0
            _stale = True
        if _stale:
            cfg.save()
        token = (args.enroll_token
                 or os.environ.get("MANGO_ENROLL_TOKEN", ""))
        local_version = _local_mcp_version(local)
        try:
            if token:
                print("Dang enroll bang ma dang ky duoc truyen vao "
                      "(tuy chon tuong thich Server cu)...")
            else:
                print("Chua co danh tinh — dang tu enroll khong can ma; "
                      "may se hien pending tren dashboard cho Quan tri "
                      "vien duyet.")
            enroll(cfg, token, cfg.data.get("machine_name", ""),
                   local_version)
        except Exception as exc:
            print(f"Enroll that bai: {exc}")
            return 1
    log(f"Client {CLIENT_VERSION} khoi dong: may={cfg.data.get('machine_name')} "
        f"({cfg.data.get('machine_id')}), server={cfg.data['server_host']}:"
        f"{cfg.data['server_port']}, tool Server duoc goi: "
        f"{len(cfg.allowed_tools)} tool.")
    link = ServerLink(cfg, local,
                      heartbeat_seconds=int(cfg.data.get("heartbeat_seconds", 30)),
                      call_timeout=int(cfg.data.get("call_timeout_seconds", 60)))
    try:
        asyncio.run(link.run_forever())
    except KeyboardInterrupt:
        print("\nNhan Ctrl+C, dang dung...")
        link.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
