"""Luu secret may trong Secret Service cua Linux (lenh `secret-tool`).

Tuong duong Keychain tren macOS / DPAPI tren Windows: secret khong
nam plaintext trong server-client.json nua, ma nam trong kho secret
cua user dang chay client (gnome-keyring hoac KWallet — chi chinh
user/may do moi doc duoc, khong can luu khoa o dau ca), khong them
dependency.

Dinh dang luu trong JSON: "secret-service:com.mango.client:machine_secret"
(chi la con tro — gia tri that nam trong Secret Service).
- protect(secret): ghi/doi secret vao Secret Service
  (secret-tool store --label ... service ... account ...), secret
  truyen qua stdin (khong lo qua argv nhu lenh `security` tren macOS),
  tra con tro "secret-service:...".
- unprotect(marker): doc secret tu Secret Service
  (secret-tool lookup service ... account ...).
- is_available(): chi Linux + co lenh `secret-tool`.

Gioi han (ghi ro de nguoi dung biet):
- Can gnome-keyring (GNOME) hoac KWallet (KDE) dang chay + D-Bus
  session: cai bang `sudo apt install gnome-keyring libsecret-tools`,
  dang nhap lai de keyring mo khoa cung phien dang nhap. Chay qua SSH
  khong co D-Bus / keyring chua mo khoa: `secret-tool` that bai ->
  protect()/unprotect() bao SecretStoreError. Code goi
  (mangoclient.config) se tu roi ve luu plaintext trong JSON (file
  quyen 600) kem canh bao ro rang, giong hanh vi cu tren may khong co
  DPAPI/Keychain — client van chay duoc, chi kem an toan hon.
- Doi user chay client hoac copy file config sang may Linux khac thi
  con tro Secret Service vo dung — phai enroll lai (lay secret moi).
  Do la hanh vi dung: secret bi lay trom cung khong dung duoc o may khac.
- `secret-tool store` doc secret tu stdin nen secret khong lo qua
  `ps` (tot hon lenh `security -w` tren macOS).
"""
import platform
import shutil
import subprocess

SECRET_PREFIX = "secret-service:"
SERVICE = "com.mango.client"
ACCOUNT = "machine_secret"


class SecretStoreError(RuntimeError):
    pass


def is_available() -> bool:
    """Secret Service co dung duoc khong (chi Linux + co lenh
    `secret-tool`)."""
    return platform.system() == "Linux" and shutil.which("secret-tool") is not None


def is_protected(value) -> bool:
    """Chuoi co phai con tro Secret Service khong ("secret-service:...")."""
    return isinstance(value, str) and value.startswith(SECRET_PREFIX)


def marker() -> str:
    """Con tro Secret Service luu trong server-client.json."""
    return f"{SECRET_PREFIX}{SERVICE}:{ACCOUNT}"


def _run_secret_tool(argv, input_text=None):
    """Chay lenh `secret-tool`, tra stdout (strip). Loi -> SecretStoreError."""
    try:
        out = subprocess.run(["secret-tool"] + argv, capture_output=True,
                             text=True, errors="replace", encoding="utf-8",
                             input=input_text, timeout=30)
    except FileNotFoundError:
        raise SecretStoreError(
            "Khong tim thay lenh `secret-tool` (cai bang: "
            "sudo apt install libsecret-tools)")
    except subprocess.TimeoutExpired:
        raise SecretStoreError(
            "Lenh `secret-tool` chay qua 30 giay (Secret Service co the "
            "dang doi nguoi dung mo khoa keyring)")
    if out.returncode != 0:
        detail = (out.stderr or out.stdout or "").strip().splitlines()
        raise SecretStoreError(
            "Lenh `secret-tool` that bai: "
            + (detail[0] if detail else f"exit {out.returncode}"))
    return (out.stdout or "").strip()


def protect(plaintext: str) -> str:
    """Ghi secret vao Secret Service (ghi de neu da co).
    Tra con tro "secret-service:...".

    Bao SecretStoreError neu khong phai Linux, khong co lenh
    `secret-tool`, hoac Secret Service khoa/tu choi (vd chay qua SSH
    khong co D-Bus / keyring chua mo khoa).
    """
    if not is_available():
        raise SecretStoreError("Secret Service chi co tren Linux (can `secret-tool`)")
    if plaintext is None:
        raise SecretStoreError("Khong luu duoc gia tri rong vao Secret Service")
    _run_secret_tool(["store", "--label", "Mango Client machine secret",
                      "service", SERVICE, "account", ACCOUNT],
                     input_text=plaintext)
    return marker()


def unprotect(value: str) -> str:
    """Doc secret tu Secret Service theo con tro "secret-service:...".

    Bao SecretStoreError neu khong phai Linux, sai dinh dang, khong
    tim thay item, hoac Secret Service khoa/tu choi."""
    if not is_available():
        raise SecretStoreError("Secret Service chi co tren Linux (can `secret-tool`)")
    if not is_protected(value):
        raise SecretStoreError("Gia tri khong phai con tro Secret Service")
    try:
        service, account = value[len(SECRET_PREFIX):].rsplit(":", 1)
    except ValueError:
        raise SecretStoreError("Con tro Secret Service sai dinh dang") from None
    return _run_secret_tool(["lookup", "service", service,
                             "account", account])


def delete() -> bool:
    """Xoa secret khoi Secret Service (dung khi go cai dat). Tra False
    neu khong co item / khong xoa duoc (khong raise)."""
    if not is_available():
        return False
    try:
        _run_secret_tool(["clear", "service", SERVICE, "account", ACCOUNT])
    except SecretStoreError:
        return False
    return True


def decrypt_if_protected(value):
    """Giai ma neu la con tro Secret Service; giu nguyen neu la
    plaintext cu (de tu migrate khi client chay lan dau). Tra
    (gia_tri, da_duoc_bao_ve). Tren may khong co Secret Service, con
    tro tra nguyen (khong giai duoc) — nguoi goi tu xu ly (giong
    keychain.py tren may khong co Keychain / dpapi.py tren may khong
    co DPAPI)."""
    if not is_protected(value):
        return value, False
    if not is_available():
        return value, True
    return unprotect(value), True
