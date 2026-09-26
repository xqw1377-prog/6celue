# -*- coding: utf-8 -*-
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

TZ = timezone(timedelta(hours=8))
CUT = datetime(2026, 8, 19, tzinfo=TZ).timestamp()
p = Path(r"C:\Users\xqw13\6celue_v5\state_live\execution_events.jsonl")
out = Path(r"C:\Users\xqw13\6celue_v5\analysis\trend_chain_20260822\live_exec_last3d.json")

ev = Counter()
src_reason = Counter()
opens = []
closes = []
blocked = []
n = 0
kept = 0
with p.open(encoding="utf-8") as f:
    for line in f:
        n += 1
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        ts = r.get("ts")
        if ts is None:
            continue
        if ts > 1e12:
            ts = ts / 1000.0
        if ts < CUT:
            continue
        kept += 1
        ev[str(r.get("event") or "")] += 1
        reason = str(r.get("reason") or "")
        stage = str(r.get("stage") or "")
        payload = r.get("payload") or {}
        es = ""
        if isinstance(payload, dict):
            es = str(payload.get("engine_source") or payload.get("signal_type") or "")
        blob = (reason + " " + es + " " + str(r.get("event"))).upper()
        if "TREND" in blob or "CONTINUATION" in blob or "REGIMEROUTER" in blob.replace(" ", ""):
            src_reason[reason[:80]] += 1
        if str(r.get("event") or "").upper() in {"OPEN", "OPEN_LONG", "OPEN_SHORT", "FILLED_OPEN", "ORDER_OPEN"} or stage == "open":
            opens.append({
                "dt": datetime.fromtimestamp(ts, TZ).isoformat(),
                "sym": r.get("symbol"),
                "side": r.get("side"),
                "event": r.get("event"),
                "stage": stage,
                "reason": reason[:120],
                "es": es,
            })
        if "BLOCK" in str(r.get("event") or "").upper() or "reject" in reason.lower() or "Denied" in reason:
            if "TREND" in blob or "RegimeRouter" in reason or "MR" in reason:
                blocked.append({
                    "dt": datetime.fromtimestamp(ts, TZ).isoformat(),
                    "sym": r.get("symbol"),
                    "event": r.get("event"),
                    "reason": reason[:160],
                })

report = {
    "scanned_lines": n,
    "kept_since_0819": kept,
    "events": dict(ev.most_common(40)),
    "trendish_reasons": dict(src_reason.most_common(30)),
    "opens_n": len(opens),
    "opens_tail": opens[-30:],
    "blocked_n": len(blocked),
    "blocked_tail": blocked[-30:],
}
out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print("kept", kept, "opens", len(opens), "blocked", len(blocked))
print("events", ev.most_common(20))
print("trendish", src_reason.most_common(15))
