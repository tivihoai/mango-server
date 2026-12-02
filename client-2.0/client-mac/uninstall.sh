#!/bin/sh
# Go cai dat Mango Client macOS 2.2.1.
#
# Cach dung (trong thu muc giai nen):
#   sh uninstall.sh            # hoi xac nhan truoc khi xoa
#   sh uninstall.sh --force    # xoa ngay khong hoi
#
# Xoa: job launchd com.mango.client, code o $HOME/Applications/MangoClient
# (hoac --install-dir), config o ~/Library/Application Support/MangoClient,
# secret trong Keychain, log o ~/Library/Logs/MangoClient.
# KHONG xoa Python hay websockets/certifi (dung chung voi chuong trinh khac).
set -e

LABEL="com.mango.client"
INSTALL_DIR="$HOME/Applications/MangoClient"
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
  printf "Go cai dat Mango Client macOS (xoa job launchd, code, config, secret Keychain)? [y/N] "
  read -r ans
  case "$ans" in
    y|Y|yes|YES) ;;
    *) echo "Huy."; exit 0;;
  esac
fi

launchctl unload "$HOME/Library/LaunchAgents/$LABEL.plist" >/dev/null 2>&1 || true
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
rm -rf "$INSTALL_DIR"
rm -rf "$HOME/Library/Application Support/MangoClient"
rm -rf "$HOME/Library/Logs/MangoClient"
security delete-generic-password -a machine_secret -s com.mango.client >/dev/null 2>&1 || true
echo "Da go cai dat Mango Client macOS."
echo "Luu y: may van con tren dashboard cua Server — xoa may o do neu khong dung nua."
