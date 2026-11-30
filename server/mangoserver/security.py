"""Hàm bảo mật dùng chung cho Mango Server 1.0.

Luật cứng: secret/password/token thô KHÔNG BAO GIỜ được ghi vào log,
audit hay file nào khác ngoài bộ nhớ lúc tạo. Server chỉ lưu SHA-256
(token/secret máy) hoặc scrypt có salt (mật khẩu quản trị, từ 1.2.2).
So sánh hash bằng hmac.compare_digest (chống timing attack).
"""
import hashlib
import hmac
import ipaddress
import json
import secrets


def sha256(value: str) -> str:
    """SHA-256 hex của một chuỗi (dùng cho token/secret máy, mã đăng ký).

    KHÔNG dùng cho mật khẩu quản trị nữa (xem hash_password): SHA-256
    không salt, quá nhanh nên brute-force rẻ.
    """
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def hash_matches(candidate: str, stored_hash: str) -> bool:
    """Kiểm tra một giá trị thô có khớp hash đã lưu không (so sánh an toàn)."""
    if not candidate or not stored_hash:
        return False
    return hmac.compare_digest(sha256(candidate), stored_hash)


# --- Mật khẩu quản trị (1.2.2): scrypt có salt ---
# Định dạng lưu: "scrypt$<salt hex 32 ký tự>$<hash hex 64 ký tự>".
# scrypt là KDF chuẩn của Python (hashlib, không thêm dependency),
# tốn bộ nhớ nên brute-force đắt hơn SHA-256 hàng nghìn lần.
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32


def hash_password(password: str) -> str:
    """Hash mật khẩu quản trị bằng scrypt + salt ngẫu nhiên."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt,
                        n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P,
                        dklen=_SCRYPT_DKLEN)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str):
    """Kiểm tra mật khẩu. Trả (ok, needs_rehash).

    - Hash scrypt ("scrypt$..."): so sánh bằng compare_digest.
    - Hash SHA-256 cũ (64 ký tự hex, trước 1.2.2): vẫn chấp nhận để
      mật khẩu cũ đăng nhập được, nhưng báo needs_rehash=True để
      người gọi nâng cấp hash ngay sau khi đăng nhập thành công.
    """
    if not password or not stored:
        return False, False
    stored = str(stored)
    if stored.startswith("scrypt$"):
        try:
            _, salt_hex, hash_hex = stored.split("$")
            dk = hashlib.scrypt(password.encode("utf-8"),
                                salt=bytes.fromhex(salt_hex),
                                n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P,
                                dklen=_SCRYPT_DKLEN)
            return hmac.compare_digest(dk.hex(), hash_hex), False
        except (ValueError, TypeError):
            return False, False
    # Tương thích ngược: SHA-256 cũ (chỉ dùng lúc chuyển đổi).
    return hash_matches(password, stored), True


def real_client_ip(request) -> str:
    """IP thật của client sau Cloudflare Tunnel.

    Khi chạy sau tunnel, uvicorn chỉ thấy IP của tunnel (localhost).
    Chỉ tin header CF-Connecting-IP / X-Forwarded-For khi peer trực
    tiếp là loopback (tức request đến qua tunnel trên cùng máy); các
    trường hợp khác dùng request.client.host như cũ để không ai giả
    được IP bằng header tự gửi. Kết hợp với uvicorn proxy_headers
    (chỉ tin forwarded header từ 127.0.0.1) trong run_server.py.
    """
    direct = ""
    try:
        direct = request.client.host if request.client else ""
    except Exception:
        direct = ""
    if not direct:
        return "unknown"
    is_loopback = False
    try:
        is_loopback = ipaddress.ip_address(direct).is_loopback
    except ValueError:
        is_loopback = direct in ("127.0.0.1", "::1", "localhost")
    if is_loopback:
        for header in ("cf-connecting-ip", "x-forwarded-for"):
            value = request.headers.get(header, "")
            if value:
                return value.split(",")[0].strip()
    return direct


def new_token(nbytes: int = 32) -> str:
    """Sinh token ngẫu nhiên, URL-safe (dùng cho enrollment, secret máy,
    token Agent, session dashboard)."""
    return secrets.token_urlsafe(nbytes)


def new_machine_id() -> str:
    """Mã máy: 'mango_' + 12 ký tự hex (cùng định dạng với client 0.14.x)."""
    return "mango_" + secrets.token_hex(6)


# --- Che tham số nhạy cảm (cùng luật với mangomcp/audit.py) ---

_SENSITIVE_KEYS = ("password", "passwd", "secret", "token")


def redact(obj):
    """Che giá trị của các khóa nhạy cảm (password/secret/token) bằng '***',
    giữ nguyên cấu trúc còn lại. Dùng trước khi ghi audit/log."""
    if isinstance(obj, dict):
        return {
            k: ("***" if any(s in str(k).lower() for s in _SENSITIVE_KEYS) else redact(v))
            for k, v in obj.items()
        }
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    return obj


def summarize_args(args, limit: int = 200) -> str:
    """Tóm tắt tham số đã che, cắt tối đa `limit` ký tự (mặc định 200,
    giống audit.summarize_args của MangoMCP)."""
    text = json.dumps(redact(args), ensure_ascii=False, default=str)
    return text[:limit]
