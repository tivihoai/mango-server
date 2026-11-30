"""Ma hoa bang DPAPI cua Windows (CryptProtectData qua ctypes).

DPAPI khoa du lieu bang tai khoan Windows (hoac SYSTEM) dang chay:
chi chinh tai khoan/may do moi giai ma duoc — khong can luu khoa o
dau ca, khong them dependency. Dung de bao ve `machine_secret` va
mat khau Windows trong file cau hinh thay vi plaintext (R3).

Dinh dang luu: "dpapi:<base64>" (chuoi ASCII, bo vua JSON).
- Tren Windows: protect() ma hoa bang DPAPI, unprotect() giai ma.
- Ngoai Windows (Linux/macOS, chi dung de dev/test): DPAPI khong co
  nen protect() bao loi DPAPIError; code goi phai tu quyet dinh (client
  that chi chay tren Windows; test tren Linux dung plaintext co chu
  thich ro rang).

Luu y: DPAPI khoa theo TAI KHOAN + MAY. Doi user chay client (vd tu
admin sang SYSTEM) hoac copy file config sang may khac thi khong giai
ma duoc nua — luc do client phai enroll lai (lay secret moi). Do la
hanh vi dung: secret bi lay trom cung khong dung duoc o may khac.
"""
import base64
import ctypes
import platform

DPAPI_PREFIX = "dpapi:"


class DPAPIError(RuntimeError):
    pass


def is_available() -> bool:
    """DPAPI co san khong (chi Windows)."""
    return platform.system() == "Windows"


def is_protected(value) -> bool:
    """Chuoi co phai dang ma hoa DPAPI khong ("dpapi:...")."""
    return isinstance(value, str) and value.startswith(DPAPI_PREFIX)


def protect(plaintext: str) -> str:
    """Ma hoa bang DPAPI (nguoi dung hien tai). Tra "dpapi:<base64>".

    Bao DPAPIError neu khong phai Windows hoac CryptProtectData loi.
    """
    if not is_available():
        raise DPAPIError("DPAPI chi co tren Windows")
    if plaintext is None:
        raise DPAPIError("Khong ma hoa duoc gia tri rong")
    data = plaintext.encode("utf-8")
    blob_in = _DataBlob(data)
    blob_out = _DataBlob()
    # CRYPTPROTECT_UI_FORBIDDEN (0x1): khong hien hop thoai nao.
    ok = ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(blob_in), None, None, None, None, 0x1,
        ctypes.byref(blob_out))
    if not ok:
        raise DPAPIError("CryptProtectData that bai")
    try:
        raw = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)
    return DPAPI_PREFIX + base64.b64encode(raw).decode("ascii")


def unprotect(value: str) -> str:
    """Giai ma chuoi "dpapi:<base64>" bang DPAPI. Bao DPAPIError neu
    khong phai Windows, sai dinh dang, hoac giai ma that bai (vd file
    config copy tu may khac / doi tai khoan chay client)."""
    if not is_available():
        raise DPAPIError("DPAPI chi co tren Windows")
    if not is_protected(value):
        raise DPAPIError("Gia tri khong phai dang DPAPI")
    try:
        raw = base64.b64decode(value[len(DPAPI_PREFIX):])
    except Exception as exc:
        raise DPAPIError(f"Base64 DPAPI khong hop le: {exc}") from None
    blob_in = _DataBlob(raw)
    blob_out = _DataBlob()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0x1,
        ctypes.byref(blob_out))
    if not ok:
        raise DPAPIError(
            "CryptUnprotectData that bai (co the file config copy tu may "
            "khac hoac doi tai khoan chay client — can enroll lai)")
    try:
        plain = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)
    return plain.decode("utf-8")


def decrypt_if_protected(value):
    """Giai ma neu la dang DPAPI; giu nguyen neu la plaintext cu
    (de tu migrate khi client chay lan dau). Tra (gia_tri, da_ma_hoa).
    Tren may khong co DPAPI, gia tri DPAPI tra nguyen (khong giai
    duoc) — nguoi goi tu xu ly."""
    if not is_protected(value):
        return value, False
    if not is_available():
        return value, True
    return unprotect(value), True


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_ulong),
                ("pbData", ctypes.POINTER(ctypes.c_char))]

    def __init__(self, data: bytes = b""):
        super().__init__()
        if data:
            buf = ctypes.create_string_buffer(data, len(data))
            self.cbData = len(data)
            self.pbData = ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))
            self._buf = buf  # giu buffer song toi khi dung xong
        else:
            self.cbData = 0
            self.pbData = None
