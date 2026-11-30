"""Xac minh chu ky Ed25519 bang Python thuan (RFC 8032) — khong them
dependency.

Client can verify goi nang cap bang khoa cong khai Ed25519 cua Server
ma khong can cai `cryptography` (may Windows chay Python portable chi
co san websockets + certifi; may nang cap tu ban cu cung khong co san
thu vien nay). Chi verify (khong ky) — du cho client.

Cai dat theo RFC 8032 (duong cong Edwards25519, a = -1):
  verify: S*B == R + H(R || A || M)*A, voi H = SHA-512, S < L.
Diem duoc giai ma co kiem tra tren duong cong (tu choi diem la).
Da test doi chieu voi thu vien `cryptography` (xem tests/test_ed25519.py):
ky bang cryptography -> verify bang module nay phai True; sua 1 byte
chu ky / doi version / doi hash -> False.
"""
import base64
import hashlib

_Q = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, _Q - 2, _Q)) % _Q
_I = pow(2, (_Q - 1) // 4, _Q)
_IDENTITY = (0, 1)


def _decode_int(data: bytes) -> int:
    return int.from_bytes(data, "little")


def _recover_x(y: int, sign: int) -> int:
    xx = (y * y - 1) * pow(_D * y * y + 1, _Q - 2, _Q) % _Q
    x = pow(xx, (_Q + 3) // 8, _Q)
    if (x * x - xx) % _Q != 0:
        x = x * _I % _Q
    if (x * x - xx) % _Q != 0:
        raise ValueError("Diem khong nam tren duong cong")
    if (x & 1) != sign:
        x = _Q - x
    return x


def _decode_point(data: bytes):
    if len(data) != 32:
        raise ValueError("Diem Ed25519 phai 32 byte")
    y = _decode_int(data) & ((1 << 255) - 1)
    sign = (data[31] >> 7) & 1
    return (_recover_x(y, sign), y)


def _point_add(p, q):
    x1, y1 = p
    x2, y2 = q
    denom_x = (1 + _D * x1 * x2 * y1 * y2) % _Q
    denom_y = (1 - _D * x1 * x2 * y1 * y2) % _Q
    x3 = (x1 * y2 + x2 * y1) * pow(denom_x, _Q - 2, _Q) % _Q
    y3 = (y1 * y2 + x1 * x2) * pow(denom_y, _Q - 2, _Q) % _Q
    return (x3, y3)


def _scalar_mult(point, scalar: int):
    scalar %= _L
    result = _IDENTITY
    addend = point
    while scalar:
        if scalar & 1:
            result = _point_add(result, addend)
        addend = _point_add(addend, addend)
        scalar >>= 1
    return result


_BASE = _decode_point(bytes.fromhex(
    "5866666666666666666666666666666666666666666666666666666666666666"))


def verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """Kiem tra chu ky Ed25519. Tra False (khong raise) khi du lieu
    sai dinh dang, diem la, S >= L, hoac chu ky khong khop."""
    if len(public_key) != 32 or len(signature) != 64:
        return False
    try:
        a = _decode_point(public_key)
        r = _decode_point(signature[:32])
    except ValueError:
        return False
    s = _decode_int(signature[32:])
    if s >= _L:
        return False
    h = _decode_int(hashlib.sha512(signature[:32] + public_key + message).digest())
    return _scalar_mult(_BASE, s) == _point_add(r, _scalar_mult(a, h))


def public_key_bytes_from_pem(pem: str) -> bytes:
    """Lay 32 byte khoa cong khai Ed25519 tu PEM SubjectPublicKeyInfo.

    DER cua khoa Ed25519 la 44 byte, 32 byte cuoi la khoa (sau BIT
    STRING). Chi chap nhan dung dinh dang nay; sai -> ValueError."""
    lines = [ln.strip() for ln in str(pem or "").splitlines()
             if ln.strip() and not ln.startswith("-----")]
    if not lines:
        raise ValueError("PEM khoa cong khai rong")
    try:
        der = base64.b64decode("".join(lines))
    except Exception as exc:
        raise ValueError(f"PEM khoa cong khai khong hop le: {exc}") from None
    if len(der) != 44:
        raise ValueError(
            f"Khoa cong khai Ed25519 phai 44 byte DER, nhan {len(der)} byte")
    return der[-32:]


def signed_payload(version: str, sha256_hex: str) -> bytes:
    """Du lieu duoc ky — PHAI GIONG HET server (packages.signed_payload):
    "mango-package-v1:<version>:<sha256>"."""
    return f"mango-package-v1:{version}:{sha256_hex}".encode("utf-8")


def verify_package(public_key_pem: str, version: str, sha256_hex: str,
                   signature_b64: str) -> bool:
    """Kiem tra chu ky cua 1 goi nang cap (version + sha256 cua zip).
    Tra False khi khoa/chu ky sai dinh dang hoac khong khop."""
    try:
        pub = public_key_bytes_from_pem(public_key_pem)
        sig = base64.b64decode(signature_b64)
    except Exception:
        return False
    return verify(pub, signed_payload(version, sha256_hex), sig)
