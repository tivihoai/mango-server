"""Mango Client cho macOS 2.2.1 — noi may Mac ra Mango Server.

Cung giao thuc voi ban Windows 2.2.1: enroll bang ma dang ky, WebSocket
(WSS) + xac thuc machine_id/secret, heartbeat 30s, scope, xoay secret,
nang cap co verify chu ky Ed25519. Khac biet duy nhat la tang may:
secret luu trong Keychain macOS (thay vi DPAPI), engine tool chay
bang lenh he thong macOS (screencapture, pbcopy/pbpaste, osascript,
CoreGraphics qua ctypes), cai dat bang launchd (thay vi Scheduled Task).

Chua duoc test tren may Mac that — xem README-macOS.md.
"""
VERSION = "2.2.1"
