#!/bin/sh
# Go Mango Server tren Linux: dung + bo systemd unit va polkit rule.
# Mac dinh GIU <root> (data, snapshots, venv) de cai lai khong mat may/
# token — giong uninstaller Windows giu data. --purge xoa sach <root>
# (mat registry/token/khoa ky; snapshot export truoc neu can giu).
set -eu
ROOT=/opt/mangoserver
PURGE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --root) ROOT=$2; shift 2 ;;
    --purge) PURGE=1; shift ;;
    *) echo "Tham so khong ro: $1" >&2; exit 2 ;;
  esac
done
[ "$(id -u)" -eq 0 ] || { echo "Can chay bang root (sudo)." >&2; exit 1; }
systemctl stop mangoserver.service 2>/dev/null || true
systemctl disable mangoserver.service 2>/dev/null || true
rm -f /etc/systemd/system/mangoserver.service
rm -f /etc/polkit-1/rules.d/49-mangoserver.rules
systemctl daemon-reload
if [ "$PURGE" -eq 1 ]; then
  rm -rf "$ROOT"
  echo "Da go Server va xoa sach $ROOT."
else
  echo "Da go Server (unit + polkit). Du lieu van o $ROOT (data/, snapshots/);"
  echo "cai lai bang install_server.sh se dung lai, hoac xoa tay neu chac chan."
fi
