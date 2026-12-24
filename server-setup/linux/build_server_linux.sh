#!/bin/sh
# Dong goi Mango Server ban Linux thanh MangoServer-<version>-linux.tar.gz
# (tuong duong MangoServer-<version>.zip ben Windows de upload trang
# Tai ve / cai tren may Linux khac). Goi chua code Server + bo cai
# server-setup/linux + requirements; KHONG chua data/khoa ky/token.
set -eu
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
REPO=$(CDPATH= cd -- "$SCRIPT_DIR/../.." && pwd)
OUT_DIR=${1:-"$REPO/server-setup"}
VERSION=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' "$REPO/server/mangoserver/__init__.py")
[ -n "$VERSION" ] || { echo "Khong doc duoc VERSION." >&2; exit 1; }
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/MangoServer-$VERSION-linux/server" \
  "$STAGE/MangoServer-$VERSION-linux/server-setup/linux"
cp -a "$REPO/server/." "$STAGE/MangoServer-$VERSION-linux/server/"
rm -rf "$STAGE/MangoServer-$VERSION-linux/server/__pycache__" \
  "$STAGE/MangoServer-$VERSION-linux/server/mangoserver/__pycache__"
cp -a "$REPO/server-setup/set_admin.py" \
  "$STAGE/MangoServer-$VERSION-linux/server-setup/set_admin.py"
cp -a "$REPO/server-setup/linux/." \
  "$STAGE/MangoServer-$VERSION-linux/server-setup/linux/"
cp -a "$REPO/requirements-server.txt" "$REPO/INSTALL.md" \
  "$STAGE/MangoServer-$VERSION-linux/"
# Script .sh trong goi phai LF + co quyen chay.
find "$STAGE" -name '*.sh' -exec chmod 755 {} +
OUT="$OUT_DIR/MangoServer-$VERSION-linux.tar.gz"
tar -czf "$OUT" -C "$STAGE" "MangoServer-$VERSION-linux"
echo "$OUT"
if command -v sha256sum >/dev/null 2>&1; then sha256sum "$OUT"; fi
