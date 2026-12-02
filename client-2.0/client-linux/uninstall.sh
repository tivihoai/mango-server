#!/bin/sh
# Go cai dat Mango Client Linux 2.2.2.
#
# Cach dung (trong thu muc giai nen):
#   sh uninstall.sh            # hoi xac nhan truoc khi xoa
#   sh uninstall.sh --force    # xoa ngay khong hoi
#
# Xoa: systemd user service mango-client.service, code o
# $HOME/.local/share/MangoClient (hoac --install-dir), config o
# ~/.config/MangoClient, secret trong Secret Service, log o
# ~/.local/share/MangoClient/logs.
# KHONG xoa Python hay websockets/certifi (dung chung voi chuong trinh khac).
set -e

UNIT="mango-client.service"
INSTALL_DIR="$HOME/.local/share/MangoClient"
FORCE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --install-dir) INSTALL_DIR="$2"; shift 2;;
    --force) FORCE=1; shift;;
    --help|-h) echo "Dung: sh uninstall.sh [--install-dir <thu-muc>] [--force]"; exit 0;;
    *) echo "Tham so la: $1"; exit 1;;
  esac
done

if [ "$FORCE" -eq 0 ]; then
  printf "Go cai dat Mango Client Linux (xoa service, code, config, secret Secret Service)? [y/N] "
  read -r ans
  case "$ans" in
    y|Y|yes|YES) ;;
    *) echo "Huy."; exit 0;;
  esac
fi

systemctl --user stop "$UNIT" >/dev/null 2>&1 || true
systemctl --user disable "$UNIT" >/dev/null 2>&1 || true
rm -f "$HOME/.config/systemd/user/$UNIT"
systemctl --user daemon-reload >/dev/null 2>&1 || true
rm -rf "$INSTALL_DIR"
rm -rf "$HOME/.config/MangoClient"
secret-tool clear service com.mango.client account machine_secret >/dev/null 2>&1 || true
echo "Da go cai dat Mango Client Linux."
echo "Luu y: may van con tren dashboard cua Server — xoa may o do neu khong dung nua."
