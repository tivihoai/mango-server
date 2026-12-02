"""Tu sua loi (self-healing) cho Mango Client Linux 2.2.2.

Port tu co che tu sua loi cua client Windows trong MangoMCP 0.15.0
(xem mangoclient/selfheal.py ben Windows): client tu phat hien mat
phan hoi tu Server, tu noi lai / chay endpoint du phong, va ghi file
heartbeat de ben ngoai biet vong lap con chay hay da ket.

Chi dung thu vien chuan Python. Khong co lenh mang nao o day — chi
logic thuan tuy + ghi file heartbeat, de test duoc tren moi he dieu
hanh.

Thiet ke (giong ban Windows, dieu chinh cho Linux):
  1. Client ghi file heartbeat (JSON) moi vong kiem tra: `loop_ts` =
     thoi diem vong lap event-loop con chay, `server_ts` = thoi diem
     nhan message gan nhat tu Server. Tren Windows, supervisor doc
     file nay de khoi dong lai client khi vong lap ket hoac khi client
     khong noi duoc Server. Tren Linux KHONG CO supervisor: systemd
     user service (`mango-client.service`, Restart=on-failure) chi
     khoi dong lai client khi process chet/crash, khong doc file
     heartbeat. File heartbeat tren Linux vi vay chi de chan doan
     (xem log / kiem tra tay), khong co ben nao tu dong hanh dong
     dua tren no — ghi ro o day de khong ai tuong systemd se lam
     viec cua supervisor.
  2. Watchdog trong client: neu qua `no_ack_seconds` khong co message
     nao tu Server (ke ca heartbeat_ack) thi ep dong WebSocket de vong
     `run_forever` noi lai ngay, khong doi TCP tu chet.
  3. Thu tu fallback khi noi lai that bai (ghi log moi buoc):
       (a) noi lai endpoint chinh voi backoff tang dan,
       (b) sau N lan that bai lien tiep: thu tung URL trong
           `fallback_urls` (neu config co),
       (c) neu goi tool local loi lien tiep: khoi dong lai engine
           local (best-effort; tren Linux engine chay trong cung
           process — DirectEngine.initialize() la no-op — nen buoc
           nay chi la thu lai nhe, leo thang that su la systemd
           khoi dong lai ca process khi no crash),
       (d) vuot nguong leo thang: chi ghi ALERT, VAN giu vong lap
           thu lai mai (khong tu thoat — thoat khi Server that su
           sap se lam may mat kha nang tu noi lai khi Server len
           lai).
  4. Khong co server du phong: `fallback_urls` mac dinh rong (quyet
     dinh cua sep Jun — chi retry endpoint chinh).
"""
import json
import os
import time
from pathlib import Path

# Nguong mac dinh. heartbeat mac dinh cua client la 30s nen
# no_ack_seconds phai lon hon 2-3 lan chu ky heartbeat + do tre mang.
DEFAULTS = {
    # Watchdog: bao nhieu giay khong co message tu Server thi ep noi lai.
    "no_ack_seconds": 90,
    # Watchdog kiem tra + ghi file heartbeat moi bao nhieu giay.
    "check_seconds": 5,
    # Sau bao nhieu lan noi that bai lien tiep thi thu fallback URLs.
    "max_failures_before_fallback": 3,
    # Sau bao nhieu lan that bai lien tiep thi ghi ALERT (van thu tiep).
    "max_failures_before_escalate": 5,
    # Danh sach URL WS du phong (vd ["wss://backup-host:8443/ws"]).
    # De trong = chi thu endpoint chinh.
    "fallback_urls": [],
    # Sau bao nhieu loi goi tool local lien tiep thi thu khoi dong lai
    # engine local (best-effort).
    "local_engine_max_failures": 3,
    # Supervisor: bao nhieu giay khong thay loop_ts moi thi coi nhu
    # vong lap ket (doc trong supervisor.json, ghi o day de tap trung).
    "heartbeat_stale_seconds": 60,
    # Supervisor: bao nhieu giay khong co server_ts moi (ma loop van
    # chay + Server toi duoc) thi khoi dong lai client.
    "server_stale_escalate_seconds": 600,
}


def load_settings(config_data):
    """Gop cai dat self-heal tu dict config (vd ClientConfig.data) voi
    mac dinh. Tra dict moi — khong sua dict goc. Gia tri sai kieu thi
    roi ve mac dinh thay vi crash client."""
    out = dict(DEFAULTS)
    if not isinstance(config_data, dict):
        return out
    raw = config_data.get("selfheal") or {}
    if not isinstance(raw, dict):
        raw = {}
    # URL du phong co the nam o muc rieng "server_fallback_urls" (canh
    # server_host, de hieu) — muc nay thang muc "selfheal" neu co.
    top_fallback = config_data.get("server_fallback_urls")
    if isinstance(top_fallback, list):
        raw = dict(raw)
        raw.setdefault("fallback_urls", [str(v) for v in top_fallback
                                         if str(v).strip()])
    for key, default in DEFAULTS.items():
        if key not in raw:
            continue
        value = raw[key]
        try:
            if isinstance(default, bool):
                out[key] = bool(value)
            elif isinstance(default, int):
                out[key] = int(value)
            elif isinstance(default, list):
                if isinstance(value, list):
                    out[key] = [str(v) for v in value if str(v).strip()]
            else:
                out[key] = value
        except (TypeError, ValueError):
            continue
    # Chan gia tri vo ly: no_ack phai lon hon chu ky kiem tra.
    if out["no_ack_seconds"] < 10:
        out["no_ack_seconds"] = 10
    if out["check_seconds"] < 1:
        out["check_seconds"] = 1
    return out


def default_heartbeat_path(config_path):
    """Duong dan file heartbeat mac dinh: canh file config, ten
    client-heartbeat.json."""
    try:
        return str(Path(str(config_path)).resolve().parent
                   / "client-heartbeat.json")
    except Exception:
        return "client-heartbeat.json"


class HeartbeatFile:
    """Ghi/doc file heartbeat JSON (ghi kieu atomic: tmp + os.replace
    de supervisor khong bao gio doc phai file dang ghi do)."""

    def __init__(self, path):
        self.path = Path(str(path))

    def write(self, state, server_ts, fail_count=0, url=""):
        """Ghi 1 lan. Khong bao gio nem exception ra ngoai (client
        khong duoc chet vi khong ghi duoc file heartbeat)."""
        now = time.time()
        data = {
            "ts": now,
            "loop_ts": now,
            "server_ts": float(server_ts or 0),
            "pid": os.getpid(),
            "state": str(state or ""),
            "fail_count": int(fail_count or 0),
            "url": str(url or ""),
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass
        return data

    @staticmethod
    def read(path):
        """Doc file heartbeat. Tra dict, hoac None neu khong doc duoc
        (chua co file / file hong — supervisor coi nhu 'chua biet',
        KHONG tu khoi dong lai chi vi thieu file)."""
        try:
            raw = Path(str(path)).read_text(encoding="utf-8")
            data = json.loads(raw)
            if not isinstance(data, dict):
                return None
            return data
        except Exception:
            return None

    @staticmethod
    def loop_stale_seconds(data, now=None):
        """So giay tu loop_ts toi nay. None neu khong co du lieu."""
        if not isinstance(data, dict):
            return None
        try:
            ts = float(data.get("loop_ts") or 0)
        except (TypeError, ValueError):
            return None
        if ts <= 0:
            return None
        return max(0.0, (time.time() if now is None else now) - ts)

    @staticmethod
    def server_stale_seconds(data, now=None):
        """So giay tu server_ts toi nay. None neu khong co du lieu."""
        if not isinstance(data, dict):
            return None
        try:
            ts = float(data.get("server_ts") or 0)
        except (TypeError, ValueError):
            return None
        if ts <= 0:
            return None
        return max(0.0, (time.time() if now is None else now) - ts)


class Watchdog:
    """Theo doi phan hoi tu Server theo dong ho monotonic (khong bi
    anh huong khi dong ho he thong bi doi gio)."""

    def __init__(self, no_ack_seconds):
        self.no_ack_seconds = float(no_ack_seconds)
        self._last_msg_mono = time.monotonic()
        self._last_msg_wall = time.time()
        self._forced = False  # da ep ngat 1 lan trong ket noi hien tai

    def note_message(self):
        """Ghi nhan 1 message tu Server (bat ky loai nao)."""
        self._last_msg_mono = time.monotonic()
        self._last_msg_wall = time.time()
        self._forced = False

    def reset_for_new_connection(self):
        """Ket noi moi: coi nhu vua co phan hoi (auth/welcome sap toi)."""
        self._last_msg_mono = time.monotonic()
        self._last_msg_wall = time.time()
        self._forced = False

    @property
    def last_msg_wall(self):
        return self._last_msg_wall

    def seconds_since_message(self, now_mono=None):
        now = time.monotonic() if now_mono is None else now_mono
        return max(0.0, now - self._last_msg_mono)

    def needs_reconnect(self, now_mono=None):
        """True neu qua nguong khong co phan hoi VA chua ep ngat trong
        ket noi nay (chi ep 1 lan/ket noi de tranh spam dong/mo)."""
        if self._forced:
            return False
        return self.seconds_since_message(now_mono) >= self.no_ack_seconds

    def mark_forced(self):
        self._forced = True
