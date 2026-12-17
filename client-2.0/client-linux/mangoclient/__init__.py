"""Mango Client cho Linux (Ubuntu) 2.2.3 — noi may Linux ra Mango Server.

Cung giao thuc voi ban Windows 2.2.1: enroll khong can ma (may moi cho duyet tren dashboard; ma dang ky
chi la tuy chon cho Server cu), WebSocket
(WSS) + xac thuc machine_id/secret, heartbeat 30s, scope, xoay secret,
nang cap co verify chu ky Ed25519. Khac biet duy nhat la tang may:
secret luu trong Secret Service qua `secret-tool` (thay vi DPAPI),
fallback file cau hinh quyen 600, engine tool chay bang lenh he thong
Linux (gnome-screenshot/scrot/grim, xdotool, wmctrl, xclip, xdg-open),
cai dat bang systemd user service (thay vi Scheduled Task).

Chua duoc test tren may Ubuntu that — xem README-linux.md.
"""
VERSION = "2.3.1"
