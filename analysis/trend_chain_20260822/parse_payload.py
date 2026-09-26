# -*- coding: utf-8 -*-
import json
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path

TZ = timezone(timedelta(hours=8))
CUT = datetime(2026, 8, 19, tzinfo=TZ).timestamp()
p = Path(r"C:\Users\xqw13\6celue_v5\state_live\execution_events.jsonl")
raws = []
sides = Counter()
syms = Counter()
trend_hits = 0
mr_denied = 0
trend_denied = 0
open_reasons = Counter()
payload_keys = Counter()
sample_payloads = []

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
        sline = line.upper()
        if "TREND" in sline or "CONTINUATION" in sline:
            trend_hits += 1
            if len(raws) < 8:
                raws.append(json.loads(line))
        if "REGIMEROUTER_MR" in sline.replace(" ", "").upper() or "RegimeRouter_MR" in line:
            mr_denied += 1
        if "RegimeRouter_Trend" in line or "TREND_DENIED" in sline:
            trend_denied += 1
        if ev == "ORDER_FILLED" and str(r.get("reason") or "") == "market_open":
            sides[str(r.get("side"))] += 1
            syms[str(r.get("symbol"))] += 1
            open_reasons[str(r.get("reason"))] += 1
            pl = r.get("payload")
            if isinstance(pl, dict):
                payload_keys.update(pl.keys())
                if len(sample_payloads) < 3:
                    sample_payloads.append(pl)

print("trend_hits", trend_hits, "mr_denied_lines", mr_denied, "trend_denied_lines", trend_denied)
print("open sides", sides)
print("open syms", syms)
print("payload keys", payload_keys)
print("sample_payload", json.dumps(sample_payloads[0] if sample_payloads else {}, ensure_ascii=False)[:800])
print("raw trend sample keys", raws[0].keys() if raws else None)
if raws:
    print(json.dumps(raws[0], ensure_ascii=False)[:1000])
