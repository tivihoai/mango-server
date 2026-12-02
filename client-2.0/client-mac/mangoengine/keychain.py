"""Luu secret may trong Keychain cua macOS (lenh `security`).

Tuong duong DPAPI tren Windows (mangoengine/dpapi.py): secret khong
nam plaintext trong server-client.json nua, ma nam trong Keychain cua
user dang chay client — chi chinh user/may do moi doc duoc, khong can
luu khoa o dau ca, khong them dependency.

Dinh dang luu trong JSON: "keychain:com.mango.client:machine_secret"
(chi la con tro — gia tri that nam trong Keychain).
- protect(secret): ghi/doi secret vao Keychain
  (security add-generic-password -U), tra con tro "keychain:...".
- unprotect(marker): doc secret tu Keychain
  (security find-generic-password -w).
- is_available(): chi macOS + co lenh `security`.

Gioi han (ghi ro de nguoi dung biet):
- Lan dau truy cap Keychain, macOS co the hien hop thoai xin phep
  ("security wants to use your confidential information...") — bam
  "Always Allow" de client chay khong can nguoi ngoi may.
- Chay qua SSH / khong co GUI, hoac Keychain dang khoa: `security`
  that bai -> protect()/unprotect() bao KeychainError. Code goi
  (mangoclient.config) se tu roi ve luu plaintext trong JSON kem
  canh bao ro rang, giong hanh vi cu tren may khong co DPAPI — client
  van chay duoc, chi kem an toan hon.
- Doi user chay client hoac copy file config sang may Mac khac thi
  con tro Keychain vo dung — phai enroll lai (lay secret moi). Do la
  hanh vi dung: secret bi lay trom cung khong dung duoc o may khac.
- Secret duoc truyen cho lenh `security` qua argv (-w): trong khoanh
  khac chay lenh, secret co the thay duoc bang `ps` boi cung user
  (hoac root). Khong co cach nao khac qua CLI `security` (no khong
  doc mat khau tu stdin).
"""
import platform
import shutil
import subprocess

KEYCHAIN_PREFIX = "keychain:"
SERVICE = "com.mango.client"
ACCOUNT = "machine_secret"


class KeychainError(RuntimeError):
    pass


def is_available() -> bool:
    """Keychain co dung duoc khong (chi macOS + co lenh `security`)."""
    return platform.system() == "Darwin" and shutil.which("security") is not None


def is_protected(value) -> bool:
    """Chuoi co phai con tro Keychain khong ("keychain:...")."""
    return isinstance(value, str) and value.startswith(KEYCHAIN_PREFIX)


def marker() -> str:
    """Con tro Keychain luu trong server-client.json."""
    return f"{KEYCHAIN_PREFIX}{SERVICE}:{ACCOUNT}"


def _run_security(argv):
    """Chay lenh `security`, tra stdout (strip). Loi -> KeychainError."""
    try:
        out = subprocess.run(["security"] + argv, capture_output=True,
                             text=True, errors="replace", encoding="utf-8",
                             timeout=30)
    except FileNotFoundError:
        raise KeychainError("Khong tim thay lenh `security` (khong phai macOS?)")
    except subprocess.TimeoutExpired:
        raise KeychainError("Lenh `security` chay qua 30 giay (Keychain co the dang doi nguoi dung xac nhan)")
    if out.returncode != 0:
        detail = (out.stderr or out.stdout or "").strip().splitlines()
        raise KeychainError(
            "Lenh `security` that bai: " + (detail[0] if detail else f"exit {out.returncode}"))
    return (out.stdout or "").strip()


def protect(plaintext: str) -> str:
    """Ghi secret vao Keychain (ghi de neu da co). Tra con tro "keychain:...".

    Bao KeychainError neu khong phai macOS, khong co lenh `security`,
    hoac Keychain khoa/tu choi (vd chay qua SSH khong co GUI).
    """
    if not is_available():
        raise KeychainError("Keychain chi co tren macOS")
    if plaintext is None:
        raise KeychainError("Khong luu duoc gia tri rong vao Keychain")
    _run_security(["add-generic-password", "-a", ACCOUNT, "-s", SERVICE,
                   "-w", plaintext, "-U"])
    return marker()


def unprotect(value: str) -> str:
    """Doc secret tu Keychain theo con tro "keychain:...".

    Bao KeychainError neu khong phai macOS, sai dinh dang, khong tim
    thay item, hoac nguoi dung tu choi / Keychain dang khoa."""
    if not is_available():
        raise KeychainError("Keychain chi co tren macOS")
    if not is_protected(value):
        raise KeychainError("Gia tri khong phai con tro Keychain")
    try:
        service, account = value[len(KEYCHAIN_PREFIX):].rsplit(":", 1)
    except ValueError:
        raise KeychainError("Con tro Keychain sai dinh dang") from None
    return _run_security(["find-generic-password", "-a", account,
                          "-s", service, "-w"])


def delete() -> bool:
    """Xoa secret khoi Keychain (dung khi go cai dat). Tra False neu
    khong co item / khong xoa duoc (khong raise)."""
    if not is_available():
        return False
    try:
        _run_security(["delete-generic-password", "-a", ACCOUNT,
                       "-s", SERVICE])
    except KeychainError:
        return False
    return True


def decrypt_if_protected(value):
    """Giai ma neu la con tro Keychain; giu nguyen neu la plaintext cu
    (de tu migrate khi client chay lan dau). Tra (gia_tri, da_duoc_bao_ve).
    Tren may khong co Keychain, con tro tra nguyen (khong giai duoc) —
    nguoi goi tu xu ly (giong dpapi.py tren may khong co DPAPI)."""
    if not is_protected(value):
        return value, False
    if not is_available():
        return value, True
    return unprotect(value), True
