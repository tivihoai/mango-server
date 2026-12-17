"""Mango Client cho macOS 2.2.4 — noi may Mac ra Mango Server.

Cung giao thuc voi ban Windows 2.2.1: enroll khong can ma (may moi cho duyet tren dashboard; ma dang ky
chi la tuy chon cho Server cu), WebSocket
(WSS) + xac thuc machine_id/secret, heartbeat 30s, scope, xoay secret,
nang cap co verify chu ky Ed25519. Khac biet duy nhat la tang may:
secret luu trong Keychain macOS (thay vi DPAPI), engine tool chay
bang lenh he thong macOS (screencapture, pbcopy/pbpaste, osascript,
CoreGraphics qua ctypes), cai dat bang launchd (thay vi Scheduled Task).

Chua duoc test tren may Mac that — xem README-macOS.md.
"""
VERSION = "2.3.0"
