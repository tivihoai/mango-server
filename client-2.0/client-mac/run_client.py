#!/usr/bin/env python3
"""Chay Mango Client macOS 2.2.1: 1 chuong trinh duy nhat, engine goi
truc tiep trong process — khong con MangoMCP Core/Agent rieng, khong
con goi HTTP qua localhost, khong con MANGO_LOCAL_BEARER.

Su dung (tren may Mac, Python 3.10+):
  python3 run_client.py
  # Mac dinh doc config o ~/Library/Application Support/MangoClient/server-client.json
  # Ghi de dia chi Server bang URL (phuc vu bo cai):
  python3 run_client.py --server-url https://your-server.example.com:8443
  # Enroll lan dau (can ma dang ky — lay tren dashboard, tab Dang ky):
  python3 run_client.py --enroll-token <ma-dang-ky>
  # Cac lan sau (da enroll): chi can chay, khong can ma nua
  python3 run_client.py

Enroll 2.2.1: BAT BUOC co ma dang ky 1 lan (24h). Server 1.2.2 da xoa
duong enroll bang URL khong can ma — may chua co ma thi client dung va
bao ro cach lay ma (dashboard -> tab Dang ky -> Tao ma moi). May enroll
xong o trang thai pending — Quan tri vien duyet tren dashboard thi may
moi noi duoc, chua duyet thi client van chay va cho.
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
                        help="Ma dang ky (BAT BUOC luc enroll lan dau; lay tren dashboard, tab Dang ky)")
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
    if not cfg.enrolled:
        # 2.2.1: ma dang ky lay theo thu tu: --enroll-token, bien moi
        # truong MANGO_ENROLL_TOKEN, roi field "enrollment_token" trong
        # server-client.json (installer ghi khi cai may moi). Ma chi
        # dung 1 lan — enroll xong se xoa khoi file ngay.
        token = (args.enroll_token or os.environ.get("MANGO_ENROLL_TOKEN", "")
                 or cfg.data.get("enrollment_token", ""))
        local_version = _local_mcp_version(local)
        if not token:
            # 2.2.1: KHONG con tu enroll bang URL (Server 1.2.2 da xoa
            # /api/enroll-request). Dung va bao ro cach lay ma.
            print("Chua enroll va khong co ma dang ky.")
            print("Lay ma dang ky tren dashboard (tab Dang ky -> Tao ma moi),")
            print("roi chay lai voi --enroll-token <ma> hoac bien moi truong")
            print("MANGO_ENROLL_TOKEN=<ma>.")
            return 1
        try:
            enroll(cfg, token, cfg.data.get("machine_name", ""), local_version)
            # Enroll xong: xoa ma dang ky khoi file (ma 1 lan, khong de lai).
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
