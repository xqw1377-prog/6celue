# -*- coding: utf-8 -*-
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

TZ = timezone(timedelta(hours=8))
CUT = datetime(2026, 8, 19, tzinfo=TZ).timestamp()
p = Path(r"C:\Users\xqw13\6celue_v5\state_live\execution_events.jsonl")
out = Path(r"C:\Users\xqw13\6celue_v5\analysis\trend_chain_20260822\live_fills_last3d.json")

fills = []
intents = []
closed = []
blocked = Counter()
block_by_sym = Counter()
engine_fills = Counter()

with p.open(encoding="utf-8") as f:
    for line in f:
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
        ev = str(r.get("event") or "")
        payload = r.get("payload") if isinstance(r.get("payload"), dict) else {}
        if ev == "GATE_BLOCKED":
            blocked[str(r.get("reason") or "")[:100]] += 1
            block_by_sym[str(r.get("symbol"))] += 1
        if ev in {"ORDER_FILLED", "INTENT_CREATED", "POSITION_CLOSED"}:
            row = {
                "dt": datetime.fromtimestamp(ts, TZ).isoformat(),
                "ev": ev,
                "sym": r.get("symbol"),
                "side": r.get("side"),
                "reason": str(r.get("reason") or "")[:140],
                "engine": payload.get("engine_source") or payload.get("signal_type") or payload.get("engine") or "",
                "regime": payload.get("regime") or "",
                "px": payload.get("price") or payload.get("entry_price") or payload.get("fill_price") or payload.get("close_price"),
                "pnl": payload.get("pnl") or payload.get("pnl_r") or payload.get("realized"),
            }
            if ev == "ORDER_FILLED":
                fills.append(row)
                engine_fills[str(row["engine"])] += 1
            elif ev == "INTENT_CREATED":
                intents.append(row)
            else:
                closed.append(row)

# look at payload keys of last fill
last_payload_keys = []
# re-scan last fill raw
# already have fills

report = {
    "fills_n": len(fills),
    "intents_n": len(intents),
    "closed_n": len(closed),
    "engine_fills": dict(engine_fills),
    "fills": fills,
    "intents": intents[-80:],
    "closed": closed,
    "blocked_top": blocked.most_common(25),
    "block_by_sym": dict(block_by_sym),
}
out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print("fills", len(fills), "engine", engine_fills)
print("intents", len(intents), "closed", len(closed))
print("blocked top", blocked.most_common(12))
if fills:
    print("fill0", fills[0])
    print("fill-1", fills[-1])
if intents:
    print("intent engines", Counter(i.get("engine") for i in intents))
    print("intent0", intents[0])
