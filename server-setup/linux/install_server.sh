#!/bin/sh
# Cai Mango Server tren Linux (Debian/Ubuntu, systemd) — tuong duong
# install_server.ps1 ben Windows:
#   1. Tao user he thong "mangoserver" (khong login).
#   2. Layout <root>/{server,data,snapshots,venv,server.log} + script
#      start/stop_server.sh o root (mac dinh root=/opt/mangoserver).
#   3. venv rieng + pip install requirements-server.txt.
#   4. Copy code Server (giu nguyen data/snapshots khi cai lai).
#   5. Quyen: root 0750, data + snapshots 0700 (chua hash token,
#      signing_key.pem) — tuong duong siet ACL ben Windows.
#   6. Mat khau quan tri + token Agent qua set_admin.py: mat khau tu
#      bien MANGO_ADMIN_PASSWORD (co thi ghi de nhu ban Windows),
#      khong co va chua dat thi sinh ngau nhien hien 1 lan; token chi
#      hien 1 lan khi tao moi. Khong in secret vao log.
#   7. systemd unit mangoserver.service (tu chay luc boot, Restart=
#      on-failure, KillMode=process) + polkit rule cho user
#      mangoserver tu restart/stop/start dung unit cua minh (nut
#      Restart + khoi phuc snapshot tren dashboard can quyen nay).
#   8. Start + kiem tra /health.
#
# Dung: sudo ./install_server.sh [--root /opt/mangoserver]
#         [--source <thu muc repo/giai nen>] [--port 8443]
#         [--host 127.0.0.1] [--no-apt]
# Bien moi truong: MANGO_ADMIN_PASSWORD, MANGO_PUBLIC_BASE_URL.
set -eu

ROOT=/opt/mangoserver
SOURCE=""
HOST=127.0.0.1
PORT=8443
USE_APT=1
while [ $# -gt 0 ]; do
  case "$1" in
    --root) ROOT=$2; shift 2 ;;
    --source) SOURCE=$2; shift 2 ;;
    --host) HOST=$2; shift 2 ;;
    --port) PORT=$2; shift 2 ;;
    --no-apt) USE_APT=0; shift ;;
    *) echo "Tham so khong ro: $1" >&2; exit 2 ;;
  esac
done

if [ "$(id -u)" -ne 0 ]; then
  echo "Can chay bang root (sudo)." >&2; exit 1
fi
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ -z "$SOURCE" ]; then
  # Repo: server-setup/linux/ -> goc repo. Goi tar.gz: cung layout.
  SOURCE=$(CDPATH= cd -- "$SCRIPT_DIR/../.." && pwd)
fi
if [ ! -f "$SOURCE/server/run_server.py" ]; then
  echo "Khong thay $SOURCE/server/run_server.py — dung --source <repo>." >&2
  exit 1
fi
if [ ! -f "$SOURCE/server-setup/set_admin.py" ]; then
  echo "Khong thay $SOURCE/server-setup/set_admin.py." >&2; exit 1
fi
command -v systemctl >/dev/null 2>&1 || {
  echo "Khong co systemctl — ban cai nay can systemd." >&2; exit 1; }

echo "[1/8] Goi he thong (python3-venv, iputils-ping cho monitor)"
if [ "$USE_APT" -eq 1 ] && command -v apt-get >/dev/null 2>&1; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
    python3 python3-venv iputils-ping ca-certificates >/dev/null
fi
command -v python3 >/dev/null 2>&1 || { echo "Thieu python3." >&2; exit 1; }
python3 -c 'import venv' 2>/dev/null || {
  echo "Thieu module venv (cai python3-venv)." >&2; exit 1; }
command -v ping >/dev/null 2>&1 || \
  echo "CANH BAO: khong co lenh ping — monitor dashboard se bao ping loi (cai iputils-ping)."

echo "[2/8] User he thong mangoserver"
if ! id mangoserver >/dev/null 2>&1; then
  useradd --system --home-dir "$ROOT" --shell /usr/sbin/nologin mangoserver
fi

echo "[3/8] Thu muc $ROOT (giu nguyen data/snapshots neu da co)"
mkdir -p "$ROOT/server" "$ROOT/data" "$ROOT/snapshots"
# Dung Server cu truoc khi ghi de code (cai lai/nang cap).
systemctl stop mangoserver.service 2>/dev/null || true

echo "[4/8] Copy code Server"
cp -a "$SOURCE/server/." "$ROOT/server/"
rm -rf "$ROOT/server/__pycache__" "$ROOT/server/mangoserver/__pycache__"
cp -a "$SOURCE/server-setup/set_admin.py" "$ROOT/server/set_admin.py"
cp -a "$SOURCE/requirements-server.txt" "$ROOT/requirements-server.txt"
cp -a "$SCRIPT_DIR/start_server.sh" "$ROOT/start_server.sh"
cp -a "$SCRIPT_DIR/stop_server.sh" "$ROOT/stop_server.sh"
chmod 755 "$ROOT/start_server.sh" "$ROOT/stop_server.sh" \
  "$ROOT/server/start_server.sh" 2>/dev/null || true

echo "[5/8] venv + thu vien"
if [ ! -x "$ROOT/venv/bin/python" ]; then
  python3 -m venv "$ROOT/venv"
fi
"$ROOT/venv/bin/python" -m pip install --quiet --upgrade pip
"$ROOT/venv/bin/python" -m pip install --quiet \
  -r "$ROOT/requirements-server.txt"

echo "[6/8] Quyen thu muc + mat khau quan tri/token"
chown -R mangoserver:mangoserver "$ROOT"
chmod 750 "$ROOT"
chmod 700 "$ROOT/data" "$ROOT/snapshots"
touch "$ROOT/server.log"
chown mangoserver:mangoserver "$ROOT/server.log"
chmod 640 "$ROOT/server.log"

TOKEN_OUT=$(mktemp)
chmod 600 "$TOKEN_OUT"
GENERATED_PW=""
if [ -n "${MANGO_ADMIN_PASSWORD:-}" ]; then
  # Co mat khau truyen vao: ghi de (nhu install_server.ps1 --force),
  # token Agent + may da enroll giu nguyen.
  MANGO_ADMIN_PASSWORD="$MANGO_ADMIN_PASSWORD" \
    runuser -u mangoserver -- "$ROOT/venv/bin/python" \
    "$ROOT/server/set_admin.py" --data-dir "$ROOT/data" \
    --token-out "$TOKEN_OUT" --force
elif [ -f "$ROOT/data/auth.json" ] && \
     grep -q '"admin_password_sha256": *"[^"]' "$ROOT/data/auth.json"; then
  runuser -u mangoserver -- "$ROOT/venv/bin/python" \
    "$ROOT/server/set_admin.py" --data-dir "$ROOT/data" \
    --token-out "$TOKEN_OUT"
else
  GENERATED_PW=$("$ROOT/venv/bin/python" -c \
    'import secrets; print(secrets.token_urlsafe(18))')
  MANGO_ADMIN_PASSWORD="$GENERATED_PW" \
    runuser -u mangoserver -- "$ROOT/venv/bin/python" \
    "$ROOT/server/set_admin.py" --data-dir "$ROOT/data" \
    --token-out "$TOKEN_OUT" --force
fi

echo "[7/8] systemd unit + polkit"
# Unit mau dung /opt/mangoserver; doi theo --root/--host/--port.
sed -e "s|/opt/mangoserver|$ROOT|g" \
  "$SCRIPT_DIR/mangoserver.service" > /etc/systemd/system/mangoserver.service
# Chen Environment host/port/public-url vao cuoi [Service] (truoc [Install]).
ENV_FILE=$(mktemp)
{
  echo "Environment=MANGO_HOST=$HOST"
  echo "Environment=MANGO_PORT=$PORT"
  if [ -n "${MANGO_PUBLIC_BASE_URL:-}" ]; then
    echo "Environment=MANGO_PUBLIC_BASE_URL=$MANGO_PUBLIC_BASE_URL"
  fi
} > "$ENV_FILE"
awk -v ENVF="$ENV_FILE" \
  'BEGIN{while((getline line < ENVF)>0) env=env line "\n"}
   /^\[Install\]/{printf "%s\n", env}
   {print}' /etc/systemd/system/mangoserver.service \
  > /etc/systemd/system/mangoserver.service.tmp
mv /etc/systemd/system/mangoserver.service.tmp \
  /etc/systemd/system/mangoserver.service
rm -f "$ENV_FILE"
# Polkit: cho user mangoserver quan ly dung unit cua minh (Restart +
# snapshot restore tren dashboard chay systemctl duoi user nay).
if [ -d /etc/polkit-1/rules.d ]; then
  cat > /etc/polkit-1/rules.d/49-mangoserver.rules <<'EOF'
// Mango Server: user mangoserver duoc start/stop/restart dung unit
// mangoserver.service (nut Restart + khoi phuc snapshot tren dashboard).
polkit.addRule(function(action, subject) {
    if (action.id == "org.freedesktop.systemd1.manage-units" &&
        subject.user == "mangoserver" &&
        action.lookup("unit") == "mangoserver.service") {
        return polkit.Result.YES;
    }
});
EOF
else
  echo "CANH BAO: khong thay /etc/polkit-1/rules.d — nut Restart/snapshot"
  echo "restore tren dashboard se loi quyen systemctl; cai polkit hoac"
  echo "cap quyen sudo gioi han cho user mangoserver."
fi
systemctl daemon-reload
systemctl enable mangoserver.service >/dev/null

echo "[8/8] Start + kiem tra /health"
systemctl restart mangoserver.service
OK=0
i=0
while [ $i -lt 30 ]; do
  if "$ROOT/venv/bin/python" -c "
import sys, urllib.request
try:
    with urllib.request.urlopen('http://127.0.0.1:$PORT/health', timeout=3) as r:
        sys.exit(0 if r.status == 200 else 1)
except Exception:
    sys.exit(1)
"; then OK=1; break; fi
  i=$((i + 1)); sleep 1
done
if [ "$OK" -ne 1 ]; then
  echo "LOI: Server khong tra /health sau 30s. Xem: journalctl -u mangoserver -n 50; tail $ROOT/server.log" >&2
  rm -f "$TOKEN_OUT"
  exit 1
fi

echo ""
echo "Mango Server da chay: http://$HOST:$PORT/dashboard (health OK)"
if [ -n "$GENERATED_PW" ]; then
  echo "Mat khau quan tri (CHI HIEN 1 LAN — luu ngay): $GENERATED_PW"
fi
if [ -s "$TOKEN_OUT" ]; then
  echo "Token Agent toan quyen (CHI HIEN 1 LAN — luu ngay):"
  cat "$TOKEN_OUT"; echo ""
fi
rm -f "$TOKEN_OUT"
echo "Tu chay luc boot: systemd unit mangoserver.service."
echo "Ra ngoai LAN: dat Cloudflare Tunnel/reverse proxy HTTPS tro vao http://127.0.0.1:$PORT (dung mo thang cong $PORT ra internet)."
