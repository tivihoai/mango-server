"""Latency metrics phía Server (1.4.0).

Router ghi mỗi machine_call: transport (Server -> máy -> Server),
tổng thời gian, và các chặng agent/client tự báo qua args._latency
(observation/inference) — client còn ghi dispatch/app/feedback trong
latency_metrics của máy. Lưu vòng 500 bản ghi trong bộ nhớ cho
dashboard/API; audit.jsonl giữ bản ghi bền theo từng lệnh.
"""
import threading
import time

_STAGES = ("observation", "transport", "inference", "dispatch",
           "app", "feedback", "total")


class LatencyStore:
    def __init__(self, capacity=500):
        self.capacity = capacity
        self._rows = []
        self._lock = threading.Lock()

    def record(self, machine_id, tool, stages, ok=True, actor=""):
        rec = {"ts": int(time.time() * 1000), "machine_id": machine_id,
               "tool": tool, "ok": bool(ok), "actor": actor}
        for key in _STAGES:
            val = (stages or {}).get(key + "_ms", (stages or {}).get(key))
            if isinstance(val, (int, float)) and val >= 0:
                rec[key + "_ms"] = round(float(val), 2)
        with self._lock:
            self._rows.append(rec)
            del self._rows[:-self.capacity]
        return rec

    @staticmethod
    def _agg(values):
        if not values:
            return None
        vals = sorted(values)

        def pct(p):
            return vals[min(len(vals) - 1,
                            int(round(p / 100.0 * (len(vals) - 1))))]
        return {"count": len(vals),
                "avg_ms": round(sum(vals) / len(vals), 2),
                "p50_ms": pct(50), "p95_ms": pct(95), "max_ms": vals[-1]}

    def summary(self, machine_id=None, limit=50):
        with self._lock:
            rows = [r for r in self._rows
                    if not machine_id or r["machine_id"] == machine_id]
        stages = {k: self._agg([r[k + "_ms"] for r in rows
                                if k + "_ms" in r]) for k in _STAGES}
        by_tool = {}
        by_machine = {}
        for r in rows:
            if "total_ms" in r:
                by_tool.setdefault(r["tool"], []).append(r["total_ms"])
                by_machine.setdefault(r["machine_id"], []).append(
                    r["total_ms"])
        return {
            "count": len(rows), "stages": stages,
            "by_tool_total": {t: self._agg(v) for t, v in
                              sorted(by_tool.items())},
            "by_machine_total": {m: self._agg(v) for m, v in
                                 sorted(by_machine.items())},
            "recent": rows[-max(1, min(int(limit or 50), 500)):],
            "note": "transport/total do Server do; observation/inference "
                    "do agent bao qua _latency; dispatch/app/feedback "
                    "nam trong latency_metrics cua client.",
        }
