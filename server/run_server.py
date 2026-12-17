#!/usr/bin/env python3
"""Mango Server 1.2 — chạy Server trên máy ảo (thư mục C:\\MangoMCPServer\\).

Sử dụng (chạy từ thư mục server/):
  # 1. Khởi tạo lần đầu: đặt mật khẩu quản trị + tạo token Agent của Quản trị viên
  python run_server.py init --data-dir ./data
  # 2. Chạy Server (cổng mặc định 8443, HTTP local — TLS do Cloudflare lo)
  python run_server.py start --data-dir ./data --host 127.0.0.1 --port 8443
  # 3. Tạo mã đăng ký cho máy mới (in ra màn hình 1 lần)
  python run_server.py enroll-token --data-dir ./data --label "may-01"

Lệnh init hỏi mật khẩu quản trị (gõ 2 lần, không hiện trên màn hình) rồi
tạo token Agent toàn quyền cho Quản trị viên (in ra 1 lần — lưu lại ngay).
"""
import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mangoserver import VERSION
from mangoserver.auth import AuthStore
from mangoserver.store import JsonStore


def _auth_store(data_dir: str) -> AuthStore:
    raw = JsonStore(f"{data_dir}/auth.json", {
        "admin_password_sha256": "",
        "enrollment_tokens": [],
        "agent_tokens": [],
        "settings": {"enrollment_ttl_seconds": 86400},
    })
    return AuthStore(raw)


def cmd_init(args) -> int:
    auth = _auth_store(args.data_dir)
    if auth.admin_password_set():
        print("Da co mat khau quan tri. Muon doi thi dung dashboard hoac xoa hash trong auth.json.")
    else:
        pw1 = getpass.getpass("Mat khau quan tri Server (nhap, khong hien): ")
        pw2 = getpass.getpass("Nhap lai mat khau quan tri: ")
        if pw1 != pw2:
            print("Hai lan nhap khac nhau. Huy.")
            return 1
        auth.set_admin_password(pw1)
        print("Da dat mat khau quan tri.")
    rec, token = auth.create_agent_token("Admin (toan quyen)", ["*"],
                                         ["read", "control", "files", "admin"])
    print()
    print("Token Agent toan quyen cua quan tri vien (CHI HIEN 1 LAN NAY — luu lai ngay):")
    print(token)
    print()
    print("Ghi chu: token nay goi duoc moi may + moi nhom tool. Giu kin nhu mat khau.")
    return 0


def cmd_enroll_token(args) -> int:
    auth = _auth_store(args.data_dir)
    token = auth.create_enrollment_token(args.label or "")
    ttl = auth.get_enrollment_ttl()
    hours = ttl / 3600
    print(f"Ma dang ky (CHI HIEN 1 LAN NAY, han {ttl} giay (~{hours:g} gio) — dua cho may moi):")
    print(token)
    return 0


def cmd_start(args) -> int:
    import uvicorn
    from mangoserver.app import build_app
    from mangoserver.store import CorruptStoreError

    auth = _auth_store(args.data_dir)
    if not auth.admin_password_set():
        print("CHUA DAT MAT KHAU QUAN TRI. Chay lenh init truoc:")
        print("  python run_server.py init --data-dir", args.data_dir)
        return 1
    try:
        app = build_app(args.data_dir, VERSION, host=args.host, port=args.port)
    except CorruptStoreError as exc:
        print(f"LOI KHOI DONG: {exc}")
        print("Server tu choi khoi dong de tranh mat du lieu.")
        return 1
    # 1.3.0 (P0): log rõ data_dir (tuyệt đối) + số máy đã load, để vụ
    # mất registry như 04-12 lộ ra ngay lúc khởi động (cả trên console
    # lẫn server.log qua start_server.bat) và trên tab Quản lý Server.
    machines = app.state.registry.list_public()
    online = sum(1 for m in machines if m.get("online"))
    print(f"Data dir : {args.data_dir}")
    print(f"May da load: {len(machines)} (online: {online}, "
          f"cho duyet: {sum(1 for m in machines if m.get('status') == 'pending')})")
    if not machines:
        print("CANH BAO: registry rong (0 may). Neu truoc day da co may, "
              "kiem tra data_dir co dung khong; ban sao luu moi nhat nam "
              f"trong {args.data_dir}/backup/.")
    print(f"Mango Server {VERSION} — dang chay tai http://{args.host}:{args.port}")
    print("  MCP endpoint : POST /mcp")
    print("  WebSocket    : /ws")
    print("  Dashboard    : /dashboard")
    print("Nhan Ctrl+C de dung.")
    # 1.2.2: proxy_headers=True để uvicorn tin X-Forwarded-For /
    # X-Forwarded-Proto từ Cloudflare Tunnel (chỉ khi tunnel nối tới
    # localhost — xem security.real_client_ip). Nhờ đó rate limiter
    # thấy IP thật của client thay vì IP của tunnel, và cookie
    # secure được đặt đúng khi truy cập qua HTTPS.
    uvicorn.run(app, host=args.host, port=args.port, log_level="info",
                proxy_headers=True, forwarded_allow_ips="127.0.0.1")
    return 0


def _snapshot_manager(args):
    from mangoserver.snapshots import SnapshotManager
    return SnapshotManager(args.data_dir, code_dir=args.code_dir,
                           root_dir=args.root_dir, port=args.port)


def cmd_snapshot_create(args) -> int:
    import json
    from mangoserver.snapshots import SnapshotError
    try:
        created = _snapshot_manager(args).create(
            name=args.name or "", snapshot_id=args.id or None,
            actor="cli")
    except SnapshotError as exc:
        print("LOI: %s" % exc)
        return 1
    print(json.dumps(created, ensure_ascii=False, indent=1))
    return 0


def cmd_snapshot_list(args) -> int:
    import json
    print(json.dumps(_snapshot_manager(args).list(),
                     ensure_ascii=False, indent=1))
    return 0


def cmd_snapshot_validate(args) -> int:
    import json
    from mangoserver.snapshots import SnapshotError
    try:
        manifest = _snapshot_manager(args).validate(args.id)
    except SnapshotError as exc:
        print("KHONG HOP LE: %s" % exc)
        return 1
    print(json.dumps({k: manifest.get(k) for k in
                      ("id", "name", "created_at", "server_version",
                       "file_count", "total_bytes", "counts")},
                     ensure_ascii=False, indent=1))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Mango Server 1.2")
    sub = parser.add_subparsers(dest="command", required=True)
    p_init = sub.add_parser("init", help="Dat mat khau quan tri + tao token quan tri vien")
    p_init.add_argument("--data-dir", default="./data")
    p_init.set_defaults(func=cmd_init)
    p_tok = sub.add_parser("enroll-token", help="Tao ma dang ky cho may moi")
    p_tok.add_argument("--data-dir", default="./data")
    p_tok.add_argument("--label", default="")
    p_tok.set_defaults(func=cmd_enroll_token)
    p_run = sub.add_parser("start", help="Chay Server")
    p_run.add_argument("--data-dir", default="./data")
    p_run.add_argument("--host", default="127.0.0.1")
    p_run.add_argument("--port", type=int, default=8443)
    p_run.set_defaults(func=cmd_start)
    # Phase 1 (ship 1.4.0): snapshot + rollback. Restore chi qua
    # dashboard (can xac nhan go id); CLI chi tao/liet ke/kiem tra.
    for cmd_name, func in (("snapshot-create", cmd_snapshot_create),
                           ("snapshot-list", cmd_snapshot_list),
                           ("snapshot-validate", cmd_snapshot_validate)):
        p_snap = sub.add_parser(cmd_name)
        p_snap.add_argument("--data-dir", default="./data")
        p_snap.add_argument("--code-dir", default=None)
        p_snap.add_argument("--root-dir", default=None)
        p_snap.add_argument("--port", type=int, default=8443)
        if cmd_name == "snapshot-create":
            p_snap.add_argument("--name", default="")
            p_snap.add_argument("--id", default="")
        if cmd_name == "snapshot-validate":
            p_snap.add_argument("--id", required=True)
        p_snap.set_defaults(func=func)
    args = parser.parse_args()
    # 1.3.0 (P0): resolve --data-dir về tuyệt đối ngay lúc khởi động —
    # đường dẫn tương đối phụ thuộc thư mục làm việc lúc chạy, từng là
    # ứng cử viên gây mất registry (server lặng lẽ tạo data mới trống).
    if hasattr(args, "data_dir"):
        args.data_dir = str(Path(args.data_dir).expanduser().resolve())
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
