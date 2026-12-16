#!/usr/bin/env python3
"""Chay Mango Client macOS 2.2.4: 1 chuong trinh duy nhat, engine goi
truc tiep trong process — khong con MangoMCP Core/Agent rieng, khong
con goi HTTP qua localhost, khong con MANGO_LOCAL_BEARER.

Su dung (tren may Mac, Python 3.10+):
  python3 run_client.py
  # Mac dinh doc config o ~/Library/Application Support/MangoClient/server-client.json
  # Ghi de dia chi Server bang URL (phuc vu bo cai):
  python3 run_client.py --server-url https://your-server.example.com:8443
  # Enroll lan dau: KHONG can ma — cu chay, client tu enroll,
  # may moi o trang thai pending cho duyet tren dashboard:
  python3 run_client.py
  # Chi khi noi Server cu con bat ma dang ky moi can truyen ma:
  python3 run_client.py --enroll-token <ma-dang-ky>

Enroll 2.2.4: khong can ma dang ky. May chua enroll thi client tu
enroll (POST /api/enroll khong kem ma), ghi log cho duyet va van
chay/cho; quan tri vien duyet tren dashboard thi may moi nhan
lenh duoc. --enroll-token / MANGO_ENROLL_TOKEN chi la tuy chon
truyen qua cho Server cu. May da co identity (machine_id + secret)
thi giu nguyen, khong enroll lai; enrollment_token cu con sot
trong config se bi xoa.
Nhan Ctrl+C de dung.
"""
import argparse
import asyncio
import json
import os
import platform
import sys
import urllib.parse
from pathlib import Path

DEFAULT_CONFIG_PATH = (Path.home() / "Library" / "Application Support"
                       / "MangoClient" / "server-client.json")

sys.path.insert(0, str(Path(__file__).resolve().parent))

# SSL macOS: neu co certifi thi tro SSL_CERT_FILE ve cacert cua no
# (Python tren macOS hay thieu chung chi goc cua he thong).
try:
    import certifi as _certifi
    os.environ.setdefault("SSL_CERT_FILE", _certifi.where())
except Exception:
    pass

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
    parser.add_argument("--config", default="",
                        help="Duong dan server-client.json (mac dinh: "
                             "~/Library/Application Support/MangoClient/server-client.json)")
    parser.add_argument("--enroll-token", default="",
                        help="Ma dang ky TUY CHON, chi can cho Server cu con bat ma "
                             "(mac dinh enroll khong can ma, may cho duyet tren dashboard)")
    parser.add_argument("--machine-name", default="",
                        help="Ten may (mac dinh: ten may Windows)")
    parser.add_argument("--server-url", default="",
                        help="URL Server dang https://host:port (ghi de server_host/port/use_tls)")
    parser.add_argument("--log-file", default="",
                        help="Ghi log ra file nay thay vi stdout (de chay an bang launchd "
                             "khong terminal van co log; mac dinh: client.log canh file config)")
    args = parser.parse_args()

    # macOS: chay bang launchd (khong co terminal) thi stdout khong co
    # noi den — chuyen huong ra file log ngay tu dau.
    if not args.config:
        args.config = str(DEFAULT_CONFIG_PATH)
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
        cfg.data["machine_name"] = platform.node() or os.environ.get("USER", "Mac")
        cfg.save()

    # Client macOS: engine chay trong cung process, khong can Bearer local.
    # Engine Config doc cung file server-client.json (1 file duy nhat).
    # (Khong co migrate mat khau Windows — khai niem Windows, khong ton
    # tai tren macOS.)
    engine_cfg = EngineConfig.load_from(args.config)
    local = DirectEngine(engine_cfg)
    try:
        local.initialize()
    except Exception as exc:
        print(f"Canh bao: khong khoi dong duoc engine ({exc}).")
    if cfg.enrolled:
        # Cai lai / nang cap tren may da co identity: giu nguyen
        # machine_id + secret, khong enroll lai. Ma dang ky cu con
        # sot trong config la stale — xoa han.
        if cfg.data.pop("enrollment_token", None) is not None:
            cfg.save()
            log("Da xoa enrollment_token cu khoi config "
                "(may da enroll, giu nguyen identity).")
    else:
        # 2.2.4: enroll KHONG can ma. Ma (neu co) lay theo thu tu:
        # --enroll-token, bien moi truong MANGO_ENROLL_TOKEN, roi
        # field "enrollment_token" trong server-client.json
        # (installer ghi khi nguoi cai truyen ma cho Server cu).
        # Khong co ma thi enroll codeless -> pending cho duyet.
        token = (args.enroll_token or os.environ.get("MANGO_ENROLL_TOKEN", "")
                 or cfg.data.get("enrollment_token", ""))
        local_version = _local_mcp_version(local)
        if token:
            log("Chua enroll: enroll bang ma dang ky duoc truyen "
                "(Server cu); may moi se cho duyet tren dashboard.")
        else:
            log("Chua enroll: tu enroll khong can ma dang ky; may moi "
                "se o trang thai pending, cho quan tri vien duyet "
                "tren dashboard.")
        try:
            enroll(cfg, token, cfg.data.get("machine_name", ""), local_version)
            # Enroll xong: xoa ma dang ky cu khoi file (stale, khong
            # de lai). _save_credential da xoa; day la lop phong thu.
            if cfg.data.pop("enrollment_token", None) is not None:
                cfg.save()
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
