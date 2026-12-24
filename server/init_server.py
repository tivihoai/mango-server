#!/usr/bin/env python3
"""Init Server khong tuong tac (tranh getpass tren SSH).

Dat mat khau quan tri + tao token Agent toan quyen cho quan tri vien.
Mat khau lay tu bien moi truong MANGO_ADMIN_PASSWORD — khong co mat
khau mac dinh. Chay duoc ca Windows lan Linux:

  Windows: C:\\MangoMCP\\python\\python.exe init_server.py [--data-dir DIR]
  Linux:   /opt/mangoserver/venv/bin/python init_server.py [--data-dir DIR]

--data-dir mac dinh: bien MANGO_DATA_DIR, neu khong thi thu muc
../data canh thu muc code (layout root/server + root/data cua ca
ban Windows C:\\MangoMCPServer va ban Linux /opt/mangoserver).
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mangoserver.auth import AuthStore
from mangoserver.store import JsonStore


def default_data_dir() -> Path:
    env = os.environ.get("MANGO_DATA_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    return Path(__file__).resolve().parent.parent / "data"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Init Mango Server (dat mat khau quan tri + token)")
    parser.add_argument("--data-dir", default=None,
                        help="Thu muc data (mac dinh: MANGO_DATA_DIR "
                             "hoac ../data canh thu muc code)")
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir).expanduser() if args.data_dir \
        else default_data_dir()
    admin_pw = os.environ.get("MANGO_ADMIN_PASSWORD", "")

    auth = AuthStore(JsonStore(
        str(data_dir / "auth.json"),
        {"admin_password_sha256": "", "enrollment_tokens": [],
         "agent_tokens": []},
    ))
    if auth.admin_password_set():
        print("Da co mat khau quan tri.")
    else:
        if not admin_pw or len(admin_pw) < 12:
            print("CHUA DAT MAT KHAU QUAN TRI: dat bien moi truong "
                  "MANGO_ADMIN_PASSWORD (toi thieu 12 ky tu) roi chay lai.")
            return 1
        auth.set_admin_password(admin_pw)
        print("Da dat mat khau quan tri.")
    rec, token = auth.create_agent_token(
        "Admin (toan quyen)", ["*"], ["read", "control", "files", "admin"])
    print("TOKEN:")
    print(token)
    print("TOKEN_ID:", rec["id"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
