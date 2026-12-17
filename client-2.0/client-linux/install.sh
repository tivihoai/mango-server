#!/bin/sh
# Cai dat Mango Client Linux (Ubuntu) 2.3.1.
#
# Cach dung (trong thu muc vua giai nen MangoClient-2.3.1-linux.zip):
#   sh install.sh --server-url https://your-server.example.com:8443
#   # KHONG can ma dang ky: client tu enroll, may moi cho duyet tren dashboard.
#   # Chi khi noi Server cu con bat ma moi them: --enroll-token <ma-dang-ky>
#   sh install.sh --help
#
# Cac buoc:
#   1. Kiem tra Linux + Python 3.10+ + cai websockets/certifi neu thieu.
#   2. Chep code vao $HOME/.local/share/MangoClient (mac dinh; doi bang
#      --install-dir). KHONG can sudo (cai trong thu muc cua user).
#   3. Tao/cap nhat ~/.config/MangoClient/server-client.json
#      (server_host/port/use_tls; ma dang ky chi ghi khi duoc
#      truyen cho Server cu). GIU LAI file cu neu da co — cai lai
#      tren may da enroll thi giu nguyen machine_id/secret, khong
#      enroll lai, va xoa enrollment_token cu con sot. File config duoc
#      chmod 600 (chi user doc duoc).
#   4. Dang ky systemd user service mango-client.service (chay luc dang
#      nhap, tu chay lai khi crash) + chay client lan dau. Neu may
#      khong chay systemd user (vd container/WSL cu) thi chi in huong
#      dan chay tay, khong bao loi.
#
# Bao mat: script nay KHONG in ma dang ky / secret ra man hinh hay log.
# Neu buoc nao that bai, script dung ngay va in ro ly do.
set -e

UNIT="mango-client.service"
INSTALL_DIR="$HOME/.local/share/MangoClient"
CONFIG_DIR="$HOME/.config/MangoClient"
CONFIG_FILE="$CONFIG_DIR/server-client.json"
SERVICE_FILE="$HOME/.config/systemd/user/$UNIT"
SERVER_URL=""
ENROLL_TOKEN=""
NO_DEPS=0

usage() {
  echo "Dung: sh install.sh --server-url https://host:8443 [--enroll-token <ma>] [--install-dir <thu-muc>] [--no-deps]"
  echo "  --server-url   URL Server dang https://host:port (BAT BUOC neu chua co server-client.json)"
  echo "  --enroll-token Ma dang ky TUY CHON, chi can cho Server cu con bat ma"
  echo "                 (mac dinh khong can ma: client tu enroll, cho duyet tren dashboard)"
  echo "  --install-dir  Thu muc cai code (mac dinh: \$HOME/.local/share/MangoClient)"
  echo "  --no-deps      Khong cai websockets/certifi (khi da cai san roi)"
  exit "${1:-0}"
}

while [ $# -gt 0 ]; do
  case "$1" in
    --server-url) SERVER_URL="$2"; shift 2;;
    --enroll-token) ENROLL_TOKEN="$2"; shift 2;;
    --install-dir) INSTALL_DIR="$2"; shift 2;;
    --no-deps) NO_DEPS=1; shift;;
    --help|-h) usage 0;;
    *) echo "Tham so la: $1"; usage 1;;
  esac
done

fail() { echo "LOI: $*" >&2; exit 1; }

[ "$(uname -s)" = "Linux" ] || fail "Script nay chi chay tren Linux (uname: $(uname -s))."
command -v python3 >/dev/null 2>&1 || fail "Khong tim thay python3. Cai Python 3.10+ (sudo apt install python3)."
PYVER="$(python3 -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
PYMAJOR="$(python3 -c 'import sys; print(sys.version_info[0])')"
PYMINOR="$(python3 -c 'import sys; print(sys.version_info[1])')"
if [ "$PYMAJOR" -lt 3 ] || { [ "$PYMAJOR" -eq 3 ] && [ "$PYMINOR" -lt 10 ]; }; then
  fail "Can Python 3.10+, may dang co Python $PYVER."
fi
echo "Python $PYVER OK."

if [ "$NO_DEPS" -eq 0 ]; then
  if python3 -c "import websockets" 2>/dev/null && python3 -c "import certifi" 2>/dev/null; then
    echo "websockets + certifi da co."
  else
    echo "Dang cai websockets + certifi (pip --user)..."
    python3 -m pip install --user --upgrade websockets certifi \
      || fail "Khong cai duoc websockets/certifi. Thu chay tay: python3 -m pip install --user websockets certifi"
  fi
fi

# 2. Chep code (giu lai server-client.json cu neu da co trong thu muc cai).
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$INSTALL_DIR"
echo "Chep code vao $INSTALL_DIR ..."
cp -R "$SRC_DIR/mangoclient" "$SRC_DIR/mangoengine" "$SRC_DIR/run_client.py" "$INSTALL_DIR/"
chmod +x "$INSTALL_DIR/run_client.py" 2>/dev/null || true
find "$INSTALL_DIR" -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true

# 3. Config.
mkdir -p "$CONFIG_DIR"
if [ ! -f "$CONFIG_FILE" ]; then
  if [ -z "$SERVER_URL" ]; then
    fail "Chua co server-client.json — can --server-url https://host:port (lay tren dashboard / tu quan tri vien)."
  fi
  cp "$SRC_DIR/server-client.example.json" "$CONFIG_FILE"
  echo "Da tao $CONFIG_FILE tu mau."
fi
# Chuan hoa config (luon chay, ke ca cai lai khong tham so):
# - Giu nguyen identity cu (machine_id/machine_secret) neu da enroll.
# - enrollment_token chi ghi khi nguoi cai truyen --enroll-token cho
#   Server cu VA may chua enroll; nguoc lai xoa ma cu con sot de
#   client enroll khong can ma (pending cho duyet tren dashboard).
python3 - "$CONFIG_FILE" "$SERVER_URL" "$ENROLL_TOKEN" <<'PYEOF'
import json, sys, urllib.parse
path, url, token = sys.argv[1], sys.argv[2], sys.argv[3]
try:
    cfg = json.loads(open(path, encoding="utf-8").read())
except Exception as exc:
    raise SystemExit(f"Config {path} khong doc duoc ({exc}) — sua/xoa file roi cai lai.")
if url:
    p = urllib.parse.urlparse(url)
    if not p.scheme or not p.hostname:
        raise SystemExit(f"URL Server khong hop le: {url}")
    cfg["server_host"] = p.hostname
    if p.port:
        cfg["server_port"] = p.port
    cfg["use_tls"] = (p.scheme == "https")
enrolled = bool(cfg.get("machine_id")) and bool(cfg.get("machine_secret"))
if token and not enrolled:
    cfg["enrollment_token"] = token
else:
    cfg.pop("enrollment_token", None)
open(path, "w", encoding="utf-8").write(json.dumps(cfg, ensure_ascii=False, indent=1))
PYEOF
echo "Da chuan hoa $CONFIG_FILE (giu identity cu neu co; ma dang ky chi ghi khi duoc truyen cho Server cu)."
# Khoa quyen file config (chi user doc duoc).
chmod 600 "$CONFIG_FILE" 2>/dev/null || true

# 4. systemd user service: ghi unit file, daemon-reload, enable + start.
mkdir -p "$HOME/.config/systemd/user" "$HOME/.local/share/MangoClient/logs"
PYTHON3="$(command -v python3)"
cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=Mango Client (noi may Linux ra Mango Server)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=$PYTHON3 $INSTALL_DIR/run_client.py --config $CONFIG_FILE
Restart=on-failure
RestartSec=5
KillMode=process
StandardOutput=append:$HOME/.local/share/MangoClient/logs/client.log
StandardError=append:$HOME/.local/share/MangoClient/logs/client.log

[Install]
WantedBy=default.target
EOF
if systemctl --user daemon-reload 2>/dev/null; then
  systemctl --user enable "$UNIT" >/dev/null 2>&1 || true
  systemctl --user restart "$UNIT" || fail "Khong khoi dong duoc service $UNIT. Thu chay tay: systemctl --user restart $UNIT"
  sleep 2
  if systemctl --user is-active --quiet "$UNIT"; then
    echo "Service $UNIT dang chay."
  else
    echo "CANH BAO: systemctl --user is-active khong thay $UNIT dang chay — kiem tra log:"
    echo "  journalctl --user -u $UNIT -n 50"
    echo "  tail -50 $HOME/.local/share/MangoClient/logs/client.log"
  fi
else
  echo "CANH BAO: khong chay duoc 'systemctl --user' (may khong chay systemd user,"
  echo "  vd container/WSL cu) — service chua duoc dang ky. Chay client bang tay:"
  echo "  python3 $INSTALL_DIR/run_client.py --config $CONFIG_FILE"
fi

echo ""
echo "XONG. Mango Client Linux 2.3.1 da cai:"
echo "  Code:   $INSTALL_DIR"
echo "  Config: $CONFIG_FILE"
echo "  Log:    $HOME/.local/share/MangoClient/logs/client.log"
echo ""
echo "Buoc tiep theo:"
echo "  1. Khong can ma dang ky: client tu enroll, may moi o trang thai"
echo "     pending cho duyet. Cai lai tren may da enroll thi giu nguyen"
echo "     identity cu, khong enroll lai."
echo "  2. Duyet may tren dashboard (tab May -> may pending -> Duyet)."
echo "  3. Cai them cong cu Linux neu can (xem README-linux.md):"
echo "       - Chuot/ban phim/cua so (X11): sudo apt install xdotool wmctrl x11-utils"
echo "       - Chup man hinh: sudo apt install gnome-screenshot (GNOME/X11) hoac grim (Wayland)"
echo "       - Clipboard: sudo apt install xclip (X11) hoac wl-clipboard (Wayland)"
echo "       - Secret Service: sudo apt install gnome-keyring libsecret-tools"
echo "       - OCR: sudo apt install tesseract-ocr"
echo "     Luu y: chuot/ban phim/cua so can phien X11 — chon 'Ubuntu on Xorg'"
echo "     o man hinh dang nhap neu dang dung Wayland."
echo "  4. Xem log: tail -f $HOME/.local/share/MangoClient/logs/client.log"
echo "     hoac: journalctl --user -u mango-client.service -f"
