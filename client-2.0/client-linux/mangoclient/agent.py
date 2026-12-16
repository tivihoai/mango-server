"""Agent client Linux 2.2.3: nối máy Linux ra Mango Server bằng WebSocket.

Cung giao thuc voi ban Windows 2.2.1 (kem co che tu sua loi cua
MangoMCP 0.15.0, xem muc 10); khac biet: secret luu trong
Secret Service qua `secret-tool` (thay vi DPAPI), updater chay lai qua
systemd user service, engine la mangoengine Linux (xem README-linux.md).

Luồng chạy:
1. Nếu chưa enroll: TỰ enroll KHÔNG CẦN MÃ (2.2.3: POST /api/enroll
   không có enrollment_token) — máy mới vào trạng thái pending,
   client ghi log chờ duyệt và vẫn nối/chờ; quản trị viên duyệt
   trên dashboard thì máy mới nhận lệnh được. Mã đăng ký
   (--enroll-token / MANGO_ENROLL_TOKEN) chỉ còn là tùy chọn
   truyền qua cho Server cũ còn bắt mã.
2. Mở WebSocket tới Server, xác thực bằng machine_id + secret.
3. Gửi heartbeat ~30s (kèm bản local, Agent có đang nối không,
   client_version + allowed_tools — §2.2).
4. Nhận heartbeat_ack có desired_scope (khác reported thì áp dụng ngay:
   ghi server-client.json + cập nhật allowed_tools trong bộ nhớ, không
   cần khởi động lại) hoặc upgrade (xem §4).
5. Nhận {"type":"call"}: kiểm tra tool có trong scope riêng của máy rồi
   thực thi qua MCP loopback local, trả kết quả về Server.
6. Nâng cấp tự động (§4): nhận upgrade_available / upgrade trong
   heartbeat_ack -> tải zip từ Server đã cấu hình (Bearer credential
   máy), kiểm tra SHA-256 + CHỮ KÝ Ed25519 (2.2.1, khóa công khai lấy
   từ Server rồi pin lại), giải nén vào staging, gửi upgrade_status
   applying, áp dụng qua updater rồi thoát để updater chạy lại client.
7. Khởi động lại máy (§4.5): nhận admin/restart_machine -> lên lịch
   shutdown của hệ điều hành sau delay_seconds (không qua tool scope).
8. Rớt nối: tự nối lại với backoff 5s -> 10s -> 30s -> 60s. Credential bị
   thu hồi (BAD_MACHINE_CREDENTIAL) thì thử lại với backoff (2.2.0+).
9. Xoay secret (2.2.1): Server báo secret_rotated / rotation_required,
   hoặc secret quá 90 ngày -> client tự xin secret mới qua
   POST /api/machine/rotate-secret, lưu (Secret Service) rồi nối lại ngay.
   Dashboard xoay secret cũng đẩy secret mới qua WS cho máy đang online.
10. Tu sua loi (2.2.2, port tu MangoMCP 0.15.0): watchdog 90s khong co
    message tu Server (ke ca heartbeat_ack) thi ep dong WS de noi lai;
    ping 20s/20s; message `call` dispatch sang tac vu rieng (tool treo
    khong ket vong doc message); goi tool local co timeout
    (call_timeout_seconds) + thu khoi dong lai engine local sau 3 loi
    lien tiep; noi lai backoff 5s -> 10s -> 30s -> 60s, sau 3 lan that
    bai lien tiep thi thu tung URL trong `server_fallback_urls` (mac
    dinh rong — khong co server du phong, chi retry endpoint chinh),
    sau 5 lan thi ghi ALERT nhung VAN thu lai mai (khong tu thoat);
    ghi file heartbeat `client-heartbeat.json` canh file config moi
    5s (tren Linux khong co supervisor doc file nay — chi de chan doan,
    systemd user service chi khoi dong lai khi process crash).

KHÔNG BAO GIỜ gửi mật khẩu Windows / mật khẩu chủ lên Server. Client
không hỏi, không hiện hộp thoại khi áp dụng scope/upgrade/restart — tự
áp dụng và ghi log tại chỗ (§4.6).
"""
import asyncio
import hashlib
import json
import math
import os
import platform
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import websockets

from mangoclient import VERSION as CLIENT_VERSION
from mangoclient.config import SECRET_ROTATION_DAYS
from mangoclient.ed25519_verify import verify_package
from mangoclient.selfheal import (HeartbeatFile, Watchdog,
                                  default_heartbeat_path, load_settings)
from mangoclient.updater import apply_update, default_restart_cmd

BACKOFF_SECONDS = [5, 10, 30, 60, 60, 60]
USER_AGENT = f"Mango-Server-Client/{CLIENT_VERSION}"


def log(msg: str):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def _post_json(url: str, payload: dict):
    """POST JSON, trả dict đã parse. Lỗi HTTP/mạng -> RuntimeError."""
    body = json.dumps(payload).encode()
    req = urllib.request.Request(
        url, data=body,
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise RuntimeError(f"POST {url} that bai (HTTP {exc.code}): {detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"Khong noi duoc Server ({url}): {exc}") from None


def _save_credential(config, data, machine_name: str):
    config.data["machine_id"] = data["machine_id"]
    # 2.2.1: luu secret bang Secret Service (Linux), khong plaintext nua.
    config.set_machine_secret(data["secret"])
    if machine_name:
        config.data["machine_name"] = machine_name
    # Ma dang ky cu (neu con trong config) la stale sau khi enroll
    # xong — xoa han, khong de lai trong file.
    config.data.pop("enrollment_token", None)
    config.save()
    log(f"Enroll xong: machine_id={data['machine_id']}, trang thai={data.get('status')}")
    if str(data.get("status") or "pending").lower() == "pending":
        log("Dang cho quan tri vien duyet may tren dashboard "
            "(pending approval) — client van chay va tu noi lai, "
            "duyet xong may se nhan lenh duoc ngay.")


def migrate_secret_to_secretstore(config) -> bool:
    """Migrate secret plaintext cu sang Secret Service (Linux) khi client
    chay lan dau sau khi len 2.2.1. Giu nguyen secret_created_at (0 =
    khong ro tuoi secret) de client tu xoay secret ngay khi noi Server
    lan dau. Tra True neu da migrate."""
    value = config.data.get("machine_secret", "") or ""
    if not value or config.secret_is_protected():
        return False
    try:
        from mangoengine.secretstore import is_available as _secretstore_available
        from mangoengine.secretstore import protect as _secretstore_protect
    except Exception:
        return False
    if not _secretstore_available():
        return False
    config.data["machine_secret"] = _secretstore_protect(value)
    config.save()
    log("Da ma hoa machine_secret bang Secret Service (migrate tu plaintext).")
    return True


def enroll(config, enrollment_token: str = "", machine_name: str = "",
           version: str = ""):
    """Enroll lay credential may ben vung (2.2.3: khong can ma).

    Mac dinh enroll KHONG can ma dang ky: payload khong co
    enrollment_token, Server tao may o trang thai pending cho
    quan tri vien duyet tren dashboard. Chi khi enrollment_token
    khac rong (nguoi cai truyen --enroll-token / MANGO_ENROLL_TOKEN
    cho Server cu con bat ma) thi moi gui kem ma do.
    """
    payload = {
        "machine_name": machine_name or config.data.get("machine_name", ""),
        "version": version,
    }
    token = str(enrollment_token or "").strip()
    if token:
        payload["enrollment_token"] = token
    data = _post_json(config.server_enroll_url, payload)
    if not data.get("ok"):
        raise RuntimeError(f"Enroll that bai: {data.get('error', 'unknown')}")
    _save_credential(config, data, machine_name)
    return data


def rotate_secret_self(config):
    """May tu xoay secret (2.2.1): POST /api/machine/rotate-secret bang
    credential hien tai -> secret moi -> luu (Secret Service) -> True.
    Secret cu con hieu luc 24h (grace) nen khong so mat noi giua chung.
    Loi -> RuntimeError (nguoi goi tu quyet dinh co thu lai khong)."""
    mid = config.data.get("machine_id", "")
    secret = config.get_machine_secret()
    if not mid or not secret:
        raise RuntimeError("Chua enroll, khong xoay duoc secret")
    req = urllib.request.Request(
        config.server_rotate_secret_url, data=b"{}",
        headers={"Authorization": f"Bearer {mid}.{secret}",
                 "Content-Type": "application/json",
                 "User-Agent": USER_AGENT},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise RuntimeError(
            f"Xoay secret that bai (HTTP {exc.code}): {detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"Khong noi duoc Server de xoay secret: {exc}") from None
    if not data.get("ok") or not data.get("secret"):
        raise RuntimeError(
            f"Xoay secret that bai: {data.get('error', 'unknown')}")
    config.set_machine_secret(data["secret"])
    config.save()
    log("Da xoay secret may (luu bang Secret Service).")
    return True


def fetch_signing_key(config) -> str:
    """Lay khoa cong khai Ed25519 cua Server (TOFU + pin, 2.2.1).

    - Da pin trong config (signing_key_pem) -> dung luon (khong goi
      Server nua — khoa doi la verify that bai, admin phai xoa field
      nay de client lay lai khoa moi).
    - Chua co -> GET /api/packages/signing-key (qua TLS), pin lai vao
      config, tra PEM. Loi -> RuntimeError.
    TOFU: lan dau tin khoa lay qua TLS; cac lan sau phai khop khoa da pin.
    """
    pem = (config.data.get("signing_key_pem") or "").strip()
    if pem:
        return pem
    url = config.server_signing_key_url
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT},
                                 method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"Khong lay duoc khoa ky cua Server (HTTP {exc.code})") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"Khong lay duoc khoa ky cua Server: {exc}") from None
    pem = str(data.get("public_key_pem", "") or "").strip()
    if not pem:
        raise RuntimeError("Server khong tra khoa cong khai Ed25519")
    config.data["signing_key_pem"] = pem
    config.save()
    log("Da lay + pin khoa cong khai Ed25519 cua Server (TOFU).")
    return pem


def download_package(config, version: str, expected_sha256: str, dest_path,
                     expected_signature: str = ""):
    """Tải zip gói nâng cấp từ đúng Server đã cấu hình (§4.2).

    Xác thực bằng credential máy (Bearer <machine_id>.<secret>). Kiểm
    tra SHA-256 sau khi tải; sai hash -> RuntimeError, không áp dụng.
    2.2.1: neu goi co chu ky Ed25519 thi verify bang khoa cong khai
    da pin (fetch_signing_key); chu ky sai -> khong ap dung. Neu client
    da pin khoa ma goi khong co chu ky (goi cu, upload truoc 1.2.2) thi
    cung tu choi — admin can upload lai goi (Server 1.2.2 ky tu dong).
    Neu Server cu (chua co chu ky) va client chua pin khoa thi chi
    kiem tra SHA-256 nhu truoc (tuong thich nguoc).
    Trả số byte đã tải.
    """
    url = config.server_package_download_url(version)
    mid = config.data.get("machine_id", "")
    secret = config.get_machine_secret()
    req = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {mid}.{secret}",
                      "User-Agent": USER_AGENT}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read()
            # Chu ky cung co the di kem header (neu Server gui).
            header_sig = resp.headers.get("X-Mango-Signature", "") or ""
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Tai goi {version} that bai (HTTP {exc.code})") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"Khong tai duoc goi {version}: {exc}") from None
    actual = hashlib.sha256(raw).hexdigest()
    if expected_sha256 and actual.lower() != expected_sha256.lower():
        raise RuntimeError(
            f"SHA-256 goi {version} khong khop (nhan {actual[:16]}..., "
            f"mong doi {expected_sha256[:16]}...) — khong ap dung")
    signature = (expected_signature or header_sig or "").strip()
    pinned_key = (config.data.get("signing_key_pem") or "").strip()
    if signature:
        pem = fetch_signing_key(config)
        if not verify_package(pem, version, actual, signature):
            raise RuntimeError(
                f"Chu ky Ed25519 goi {version} khong hop le — khong ap dung "
                "(goi co the bi gia mao hoac khoa Server da doi)")
        log(f"Chu ky Ed25519 goi {version} hop le")
    elif pinned_key:
        raise RuntimeError(
            f"Goi {version} khong co chu ky Ed25519 trong khi client da pin "
            "khoa ky — khong ap dung (upload lai goi tren Server 1.2.2+)")
    Path(dest_path).write_bytes(raw)
    return len(raw)


class ServerLink:
    """Vòng lặp nối WebSocket tới Server. `local` là đối tượng có method
    call_tool(name, args) -> dict (mặc định: LocalMcpClient tới 0.14.x)."""

    def __init__(self, config, local, heartbeat_seconds: int = 30,
                 call_timeout: int = 60):
        self.config = config
        self.local = local
        self.heartbeat_seconds = heartbeat_seconds
        self.call_timeout = call_timeout
        self.version = ""
        self.agent_connected = False
        self._stop = False
        self._fail_count = 0
        self._ws = None
        self._upgrading_version = None
        self._upgrade_applied = False
        # 2.2.2 — tu sua loi (self-healing), port tu MangoMCP 0.15.0.
        self._sh = load_settings(config.data)
        self._watchdog = Watchdog(self._sh["no_ack_seconds"])
        hb_path = (config.data.get("selfheal") or {}).get("heartbeat_file") \
            if isinstance(config.data.get("selfheal"), dict) else ""
        self._hb = HeartbeatFile(hb_path or default_heartbeat_path(config.path))
        self._state = "starting"  # starting|connected|reconnecting
        self._pending_calls = set()
        self._local_fail_count = 0
        self._url_index = 0
        self._escalated = False

    def stop(self):
        self._stop = True

    # -- Tu sua loi: theo doi phan hoi + file heartbeat (2.2.2) -------
    def _note_server_message(self):
        """Ghi nhan 1 message tu Server (bat ky loai nao) — bang chung
        ket noi van song, dung cho watchdog + file heartbeat."""
        self._watchdog.note_message()

    def _write_heartbeat_file(self):
        """Ghi file heartbeat 1 lan (loop_ts = vong lap van chay)."""
        self._hb.write(self._state, self._watchdog.last_msg_wall,
                       fail_count=self._fail_count,
                       url=self._current_url() or "")

    def _current_url(self):
        urls = self._url_candidates()
        if not urls:
            return ""
        return urls[min(self._url_index, len(urls) - 1)]

    def _url_candidates(self):
        try:
            return list(self.config.ws_url_candidates())
        except Exception:
            return []

    async def _heartbeat_file_loop(self):
        """Tac vu chay XUYEN SUOT run_forever (ke ca luc dang backoff
        cho noi lai): ghi file heartbeat moi check_seconds. Tren
        Windows, day la tin hieu 'vong lap con chay' cho supervisor;
        tren Linux khong co supervisor — file chi de chan doan (xem
        mangoclient/selfheal.py), systemd user service chi khoi dong
        lai khi process crash."""
        while not self._stop:
            try:
                self._write_heartbeat_file()
            except Exception:
                pass
            await asyncio.sleep(self._sh["check_seconds"])

    async def _watchdog_loop(self, ws):
        """Tac vu chay trong 1 ket noi: neu qua no_ack_seconds khong
        co message nao tu Server thi ep dong WebSocket de vong
        run_forever noi lai ngay (khong doi TCP tu chet). Chi ep 1
        lan/ket noi."""
        while not self._stop:
            await asyncio.sleep(self._sh["check_seconds"])
            if self._watchdog.needs_reconnect():
                idle = self._watchdog.seconds_since_message()
                log(f"TU SUA: khong co phan hoi tu Server {idle:.0f}s "
                    f"(nguong {self._sh['no_ack_seconds']}s) — ep ngat "
                    "WebSocket de noi lai.")
                self._watchdog.mark_forced()
                try:
                    await ws.close()
                except Exception:
                    pass
                return

    async def _status_refresh_loop(self):
        """Lam moi version/agent_connected dinh ky (chay trong thread
        rieng) de heartbeat gui len Server luon moi — khong bao gio
        chay dong bo trong WS handler (loi 2 lan PC1 offline)."""
        while not self._stop:
            await asyncio.sleep(60)
            try:
                await asyncio.to_thread(self.refresh_local_status)
            except Exception:
                pass

    async def _reinit_local_engine(self):
        """Thu khoi dong lai engine local (best-effort) khi goi tool
        local loi lien tiep. Tren Linux engine chay TRONG CUNG process
        (DirectEngine, khong co IPC 8766 / engine rieng nhu Windows)
        nen initialize() la no-op — buoc nay chi la thu lai nhe.
        Leo thang that su tren Linux la systemd user service
        (Restart=on-failure) khoi dong lai ca process khi no crash
        (khong co supervisor)."""
        try:
            await asyncio.to_thread(self.local.initialize)
            log("TU SUA: da thu khoi dong lai engine local.")
            return True
        except Exception as exc:
            log(f"TU SUA: khoi dong lai engine local that bai ({exc}).")
            return False

    def refresh_local_status(self):
        """Đọc version + agent_connected từ MCP local (best-effort)."""
        try:
            status = self.local.call_tool("mango_status", {})
            text = status.get("content", [{}])[0].get("text", "{}")
            info = json.loads(text)
            self.version = str(info.get("version", ""))
        except Exception:
            self.version = ""
        try:
            ctrl = self.local.call_tool("control_status", {})
            text = ctrl.get("content", [{}])[0].get("text", "{}")
            info = json.loads(text)
            self.agent_connected = bool(info.get("control_active", False))
        except Exception:
            self.agent_connected = False

    # -- Heartbeat mở rộng (§2.2) -------------------------------------
    def build_heartbeat(self):
        return {
            "type": "heartbeat",
            "version": self.version,
            "agent_connected": self.agent_connected,
            "client_version": self.config.client_version,
            "allowed_tools": sorted(self.config.allowed_tools),
        }

    def apply_desired_scope(self, scope):
        """Áp dụng scope Quản trị viên đặt: ghi server-client.json + cập nhật bộ
        nhớ ngay, không cần khởi động lại. Trả True nếu đã áp dụng."""
        if not isinstance(scope, list):
            return False
        cleaned = [str(t) for t in scope if isinstance(t, str) and t.strip()]
        if cleaned == sorted(self.config.allowed_tools):
            return False  # đã đúng scope rồi, không ghi lại
        self.config.data["server_allowed_tools"] = cleaned
        self.config.save()
        log(f"Ap dung scope moi tu Server: {len(cleaned)} tool "
            f"({', '.join(cleaned[:5])}{'...' if len(cleaned) > 5 else ''})")
        return True

    # -- Xoay secret (2.2.1) ------------------------------------------
    async def _maybe_rotate(self) -> bool:
        """Thu xoay secret qua Server. Tra True neu xoay xong (nguoi
        goi nen noi lai ngay). Loi (vd Server cu chua co endpoint xoay)
        thi chi log canh bao roi chay tiep voi secret cu — KHONG pha
        vong noi (khong thi client cu se rot noi mai)."""
        try:
            await asyncio.to_thread(rotate_secret_self, self.config)
        except Exception as exc:
            log(f"Canh bao: khong xoay duoc secret ({exc}) — giu secret "
                "cu, se thu lai lan sau.")
            return False
        return True

    # -- upgrade_status (§4.2, best-effort) ----------------------------
    async def send_upgrade_status(self, ws, version, status, detail=""):
        if ws is None:
            return
        try:
            await ws.send(json.dumps({
                "type": "upgrade_status", "version": version,
                "status": status, "detail": str(detail)[:500],
            }))
        except Exception as exc:
            log(f"Khong gui duoc upgrade_status {status}: {exc}")

    # -- Nâng cấp tự động (§4.2, §4.3) ---------------------------------
    def _client_dir(self):
        return Path(__file__).resolve().parent.parent

    async def _handle_upgrade(self, info, ws):
        """Xử lý 1 lệnh nâng cấp. Trả True nếu đã áp dụng + client cần
        thoát ngay (updater sẽ chạy lại client); False nếu không."""
        if not isinstance(info, dict):
            return False
        version = str(info.get("version", "") or "")
        sha256 = str(info.get("sha256", "") or "")
        signature = str(info.get("signature", "") or "")
        requires_restart = bool(info.get("requires_restart", False))
        if not version or version == self.config.client_version:
            return False  # đã đúng bản, hoặc lệnh thiếu version
        if self._upgrading_version == version:
            return False  # đang tải/áp dụng bản này rồi
        self._upgrading_version = version
        log(f"Nang cap len client {version} (requires_restart={requires_restart})")
        await self.send_upgrade_status(ws, version, "downloading")
        tmpdir = Path(tempfile.mkdtemp(prefix="mango-upgrade-"))
        try:
            zip_path = tmpdir / f"client-{version}.zip"
            size = await asyncio.to_thread(
                download_package, self.config, version, sha256, zip_path,
                signature)
            log(f"Da tai goi {version} ({size} byte), SHA-256 khop")
            staging = tmpdir / "staging"
            staging.mkdir(exist_ok=True)
            with zipfile.ZipFile(zip_path) as zf:
                zf.extractall(staging)
            await self.send_upgrade_status(ws, version, "applying")
            restart_cmd = default_restart_cmd(self._client_dir(), self.config.path)
            script = apply_update(staging, self._client_dir(), restart_cmd,
                                  requires_restart)
            log(f"Da ghi updater {script}; client thoat de ap dung ban {version}")
            self._upgrade_applied = True
            return True
        except Exception as exc:
            log(f"Nang cap {version} THAT BAI: {exc}")
            await self.send_upgrade_status(ws, version, "failed", str(exc))
            self._upgrading_version = None
            return False

    async def _apply_heartbeat_ack(self, msg, ws):
        """Xử lý heartbeat_ack: desired_scope + upgrade (§2.2, §4.2).

        2.2.1: Server báo rotation_required -> tự xoay secret rồi nối
        lại ngay (raise _Reconnect). Xoay lỗi thì chạy tiếp (xem
        _maybe_rotate)."""
        if msg.get("rotation_required"):
            log("Server yeu cau xoay secret — dang xin secret moi...")
            if await self._maybe_rotate():
                raise _Reconnect()
        scope = msg.get("desired_scope")
        if scope is not None:
            self.apply_desired_scope(scope)
        upgrade = msg.get("upgrade")
        if isinstance(upgrade, dict) and upgrade.get("version"):
            return await self._handle_upgrade(upgrade, ws)
        return False

    # -- Khởi động lại máy (§4.5) --------------------------------------
    @staticmethod
    def restart_command(delay_seconds: int, windows=None):
        """Lệnh restart của hệ điều hành. `windows=None` = tự nhận."""
        delay = max(0, int(delay_seconds))
        if windows is None:
            windows = platform.system() == "Windows"
        if windows:
            return ["shutdown", "/r", "/t", str(delay)]
        minutes = math.ceil(delay / 60) if delay > 0 else 0
        return ["shutdown", "-r", f"+{minutes}"]

    def restart_machine(self, delay_seconds: int, windows=None):
        """Lên lịch khởi động lại máy (không qua tool scope). Trả lệnh
        đã chạy. Ghi log rõ để tra cứu sau (§4.6)."""
        cmd = self.restart_command(delay_seconds, windows=windows)
        log(f"Lenh khoi dong lai may tu Server: {' '.join(cmd)}")
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL)
        return cmd

    async def execute_call(self, tool: str, args: dict):
        """Thực thi 1 lệnh từ Server. Kiểm tra scope riêng của máy trước,
        rồi gọi MCP local. Trả (ok, result_dict).

        2.2.2: goi local luon co timeout (call_timeout_seconds, mac
        dinh 60s — truoc day field nay co nhung khong ai dung) de 1
        tool treo khong giu mai vong xu ly message; loi local lien
        tiep thi dem de leo thang (thu khoi dong lai engine local)."""
        if tool not in self.config.allowed_tools:
            return False, {"error": "SERVER_SCOPE_DENIED",
                           "message": f"May khong cho Server goi tool {tool}"}
        try:
            result = await asyncio.wait_for(
                asyncio.to_thread(self.local.call_tool, tool, args or {}),
                timeout=self.call_timeout)
        except asyncio.TimeoutError:
            self._local_fail_count += 1
            log(f"TU SUA: goi tool local '{tool}' qua {self.call_timeout}s "
                f"chua xong (loi lien tiep: {self._local_fail_count}).")
            return False, {"error": "LOCAL_CALL_TIMEOUT",
                           "message": f"Tool {tool} qua {self.call_timeout}s "
                                      "chua tra loi"}
        except Exception as exc:
            self._local_fail_count += 1
            if self._local_fail_count >= self._sh["local_engine_max_failures"]:
                log(f"TU SUA: goi tool local loi {self._local_fail_count} lan "
                    "lien tiep — thu khoi dong lai engine local.")
                await self._reinit_local_engine()
                self._local_fail_count = 0
            return False, {"error": "LOCAL_MCP_ERROR", "message": str(exc)[:500]}
        self._local_fail_count = 0
        if isinstance(result, dict) and result.get("isError"):
            return False, {"error": "LOCAL_TOOL_ERROR", "message": str(result)[:500]}
        return True, result

    async def _handle_call_message(self, ws, msg):
        """Xu ly 1 message 'call' trong tac vu RIENG (khong await truc
        tiep trong vong doc message): 1 tool treo/khong tra loi khong
        bao gio lam ket vong xu ly message nua — cac message khac
        (heartbeat_ack, upgrade, admin) van duoc xu ly binh thuong.
        Tac vu ket thuc thi gui 'result' ve Server; neu ket noi da
        rot thi bo qua."""
        call_id = msg.get("call_id")
        tool = str(msg.get("tool", ""))
        args = msg.get("args", {}) or {}
        ok, result = await self.execute_call(tool, args)
        try:
            await ws.send(json.dumps({
                "type": "result", "call_id": call_id,
                "ok": ok,
                "result": result if ok else {},
                "error": "" if ok else str(result.get("message", "")),
                "error_code": "" if ok else str(result.get("error", "")),
            }))
        except Exception:
            pass  # ket noi da rot — ket qua khong gui duoc nua

    async def _heartbeat_loop(self, ws):
        while not self._stop:
            try:
                await ws.send(json.dumps(self.build_heartbeat()))
            except Exception:
                return
            await asyncio.sleep(self.heartbeat_seconds)

    async def _run_once(self, url):
        """1 lần nối tới 1 URL: xác thực, heartbeat, xử lý lệnh tới khi rớt.

        2.2.2: ping_interval/ping_timeout de thu vien WS tu phat hien
        ket noi chet nua duong; watchdog rieng ep ngat khi qua nguong
        khong co phan hoi; message 'call' dispatch sang tac vu rieng
        (khong await truc tiep — 1 tool treo khong ket vong doc)."""
        mid = self.config.data.get("machine_id", "")
        secret = self.config.get_machine_secret()
        log(f"Noi toi Server: {url}")
        self._watchdog.reset_for_new_connection()
        self._write_heartbeat_file()
        async with websockets.connect(
                url, max_size=10 * 1024 * 1024,
                ping_interval=20, ping_timeout=20,
                open_timeout=10, close_timeout=5) as ws:
            self._ws = ws
            await ws.send(json.dumps({"type": "auth", "machine_id": mid, "secret": secret}))
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=10)
            except asyncio.TimeoutError:
                raise RuntimeError("Server khong tra loi xac thuc trong 10s")
            msg = json.loads(raw)
            if msg.get("type") == "error":
                raise _AuthError(str(msg.get("error", "AUTH_FAILED")))
            if msg.get("type") != "welcome":
                raise RuntimeError(f"Server tra message la: {msg.get('type')}")
            self._note_server_message()
            self._state = "connected"
            log(f"Da noi Server. Trang thai may: {msg.get('status')}")
            if str(msg.get("status") or "").lower() == "pending":
                log("May dang cho quan tri vien duyet tren dashboard "
                    "(pending approval) — client van chay va cho.")
            if str(msg.get("status") or "").lower() == "pending":
                log("May dang cho quan tri vien duyet tren dashboard "
                    "(pending approval) — client van chay va cho.")
            self._fail_count = 0
            self._escalated = False
            self._url_index = 0  # noi thanh cong -> lan sau thu lai chinh
            # 2.2.1: secret da bi xoay (admin bam xoay / secret cu trong
            # grace) hoac secret qua 90 ngay -> xin secret moi roi noi
            # lai ngay voi secret moi. Xoay loi (Server cu) thi chay
            # tiep voi secret cu (xem _maybe_rotate).
            hb = wd = st = None  # khoi tao truoc de finally luon dung duoc
            if msg.get("secret_rotated"):
                log("Server bao secret da bi xoay — dang xin secret moi...")
                if await self._maybe_rotate():
                    raise _Reconnect()
            elif self.config.secret_age_days() > SECRET_ROTATION_DAYS:
                log(f"Secret may da qua {SECRET_ROTATION_DAYS} ngay — tu xoay...")
                if await self._maybe_rotate():
                    raise _Reconnect()
            hb = asyncio.create_task(self._heartbeat_loop(ws))
            wd = asyncio.create_task(self._watchdog_loop(ws))
            st = asyncio.create_task(self._status_refresh_loop())
            try:
                async for raw in ws:
                    try:
                        msg = json.loads(raw)
                    except Exception:
                        continue
                    self._note_server_message()
                    mtype = msg.get("type")
                    if mtype == "call":
                        task = asyncio.create_task(
                            self._handle_call_message(ws, msg))
                        self._pending_calls.add(task)
                        task.add_done_callback(self._pending_calls.discard)
                    elif mtype == "admin":
                        action = msg.get("action", "")
                        log(f"Lenh quan tri tu Server: {action}")
                        if action == "disconnect":
                            return
                        elif action == "status":
                            try:
                                await ws.send(json.dumps(self.build_heartbeat()))
                            except Exception:
                                return
                        elif action == "apply_scope":
                            self.apply_desired_scope(msg.get("scope"))
                        elif action == "rotate_secret":
                            # 2.2.1: dashboard vua xoay secret, day secret
                            # moi cho may dang online (message la JSON
                            # {"secret": ...}). Luu (Secret Service) roi noi lai
                            # ngay. Khong co secret trong message (Server
                            # cu) thi tu xin secret moi.
                            new_secret = ""
                            try:
                                payload = json.loads(msg.get("message", "") or "{}")
                                new_secret = str(payload.get("secret", "") or "")
                            except Exception:
                                new_secret = ""
                            if new_secret:
                                try:
                                    self.config.set_machine_secret(new_secret)
                                    self.config.save()
                                except Exception as exc:
                                    log(f"Khong luu duoc secret moi ({exc}) — giu secret cu.")
                                    break
                                log("Da nhan secret moi tu dashboard (Secret Service), noi lai...")
                            else:
                                log("Dashboard xoay secret — tu xin secret moi...")
                                if not await self._maybe_rotate():
                                    break
                            raise _Reconnect()
                        elif action == "restart_machine":
                            delay = msg.get("delay_seconds", 60)
                            try:
                                delay = int(delay)
                            except (TypeError, ValueError):
                                delay = 60
                            await self.send_upgrade_status(
                                ws, self.config.client_version, "restarting",
                                f"Khoi dong lai may sau {delay}s theo lenh Server")
                            self.restart_machine(delay)
                    elif mtype == "upgrade_available":
                        if await self._handle_upgrade(msg, ws):
                            self._stop = True
                            return
                    elif mtype == "heartbeat_ack":
                        if await self._apply_heartbeat_ack(msg, ws):
                            self._stop = True
                            return
            finally:
                for _task in (hb, wd, st):
                    if _task is not None:
                        _task.cancel()
                for task in list(self._pending_calls):
                    task.cancel()
                self._pending_calls.clear()
                self._ws = None
                self._state = "reconnecting"
                self._write_heartbeat_file()

    async def run_forever(self):
        """Chạy mãi: nối -> rớt -> backoff -> nối lại. Dừng khi gọi stop()
        hoặc đã áp dụng nâng cấp (updater chạy lại client mới).

        2.2.0: XAC THUC THAT BAI KHONG DUNG NUA. Truoc day gap
        BAD_MACHINE_CREDENTIAL (registry Server bi mat / may chua duoc
        duyet lai) thi client dung han, phai khoi dong lai may moi noi
        lai duoc. Gio client thu lai voi backoff nhu loi ket noi thuong,
        de may tu noi lai khi Server san sang (Server 1.2.2 tu ghi
        pending cho may cu) ma khong can khoi dong lai may.

        2.2.1: khoi dong thi migrate secret plaintext cu sang Secret Service
        (Linux). Xoay secret xong thi noi lai NGAY (khong backoff).

        2.2.2 — tu sua loi (port tu MangoMCP 0.15.0):
        - Thu tu fallback: endpoint chinh that bai lien tiep qua
          `max_failures_before_fallback` lan thi chuyen sang tung URL
          trong `server_fallback_urls`; noi thanh cong thi quay ve
          endpoint chinh o lan sau. Mac dinh danh sach rong (khong co
          server du phong — quyet dinh cua sep Jun) nen chi retry
          endpoint chinh.
        - Vuot `max_failures_before_escalate` lan: chi ghi ALERT, VAN
          thu lai mai (khong tu thoat — thoat khi Server sap se lam
          may mat kha nang tu noi lai khi Server len lai).
        - Tac vu ghi file heartbeat chay xuyen suot (ke ca luc backoff)
          de biet vong lap con chay hay da ket (tren Linux chi de chan
          doan — khong co supervisor).
        """
        # 2.2.1: migrate secret plaintext cu sang Secret Service khi chay lan dau.
        try:
            migrate_secret_to_secretstore(self.config)
        except Exception as exc:
            log(f"Khong migrate duoc secret sang Secret Service: {exc}")
        await asyncio.to_thread(self.refresh_local_status)
        hb_file_task = asyncio.create_task(self._heartbeat_file_loop())
        try:
            while not self._stop:
                urls = self._url_candidates()
                if not urls:
                    log("Khong co URL Server nao (thieu server_host) — "
                        "cho 60s roi thu lai.")
                    await asyncio.sleep(60)
                    continue
                if self._url_index >= len(urls):
                    self._url_index = 0
                url = urls[self._url_index]
                try:
                    await self._run_once(url)
                    if self._stop:
                        break
                    log("Mat noi Server, se noi lai...")
                except _Reconnect:
                    # Vua xoay secret xong: noi lai ngay voi secret moi,
                    # khong cho backoff.
                    log("Da co secret moi, noi lai ngay...")
                    self._fail_count = 0
                    self._url_index = 0
                    continue
                except _AuthError as exc:
                    # 2.2.0: khong dung. Thu lai voi backoff de tu noi lai
                    # khi Server khoi phuc/duyet lai, khong can khoi dong may.
                    log(f"XAC THUC THAT BAI ({exc}). Se thu lai sau backoff "
                        "(khong can khoi dong lai may).")
                except Exception as exc:
                    log(f"Loi ket noi: {exc}")
                if self._stop:
                    break
                self._fail_count += 1
                # 2.2.2 — leo thang theo so lan that bai lien tiep.
                if (len(urls) > 1 and self._fail_count
                        >= self._sh["max_failures_before_fallback"]):
                    prev = self._url_index
                    self._url_index = (self._url_index + 1) % len(urls)
                    log(f"TU SUA: endpoint {urls[prev]} that bai "
                        f"{self._fail_count} lan lien tiep — chuyen sang "
                        f"endpoint du phong {urls[self._url_index]}.")
                if (self._fail_count >= self._sh["max_failures_before_escalate"]
                        and not self._escalated):
                    self._escalated = True
                    log(f"TU SUA ALERT: da that bai {self._fail_count} lan "
                        "lien tiep — van thu lai voi backoff; tren Linux "
                        "khong co supervisor, systemd user service chi "
                        "khoi dong lai khi process crash.")
                idx = min(self._fail_count - 1, len(BACKOFF_SECONDS) - 1)
                wait = BACKOFF_SECONDS[idx]
                log(f"Noi lai sau {wait}s (lan thu {self._fail_count})...")
                await asyncio.sleep(wait)
        finally:
            hb_file_task.cancel()
        if self._upgrade_applied:
            log("Client thoat de updater ap dung ban moi.")
        else:
            log("Client dung.")


class _AuthError(RuntimeError):
    pass


class _Reconnect(RuntimeError):
    """Noi lai ngay voi credential moi (sau khi xoay secret)."""
    pass
