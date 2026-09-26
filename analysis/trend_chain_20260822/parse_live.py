# -*- coding: utf-8 -*-
import json
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path

TZ = timezone(timedelta(hours=8))
ROOT = Path(r"C:\Users\xqw13\6celue_v5\state_live")
OUT = Path(r"C:\Users\xqw13\6celue_v5\analysis\trend_chain_20260822\live_parse.json")

def load_jsonl(p, max_n=500000):
    rows = []
    if not p.exists() or p.stat().st_size == 0:
        return rows
    with p.open(encoding="utf-8") as f:
        for i, line in enumerate(f):
            if i >= max_n:
                break
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                continue
    return rows

report = {"files": {}}
for name in ["execution_events.jsonl", "exit_audit_live.jsonl", "exit_audit.jsonl", "entry_trace.jsonl"]:
    p = ROOT / name
    report["files"][name] = {"exists": p.exists(), "size": p.stat().st_size if p.exists() else 0}

# entry_trace
et = load_jsonl(ROOT / "entry_trace.jsonl", 200000)
report["entry_trace_n"] = len(et)
if et:
    report["entry_trace_keys"] = list(et[-1].keys())
    report["entry_trace_sample"] = et[-1]
    src = Counter()
    for r in et:
        src[str(r.get("engine_source") or r.get("signal_type") or r.get("src") or "")] += 1
    report["entry_src"] = dict(src)

ex = load_jsonl(ROOT / "execution_events.jsonl", 200000)
report["exec_n"] = len(ex)
if ex:
    report["exec_keys"] = list(ex[-1].keys())
    report["exec_sample"] = {k: ex[-1].get(k) for k in list(ex[-1])[:30]}
    evc = Counter(str(r.get("event") or r.get("type") or r.get("action") or "") for r in ex)
    report["exec_event"] = dict(evc.most_common(30))
    src = Counter(str(r.get("engine_source") or r.get("signal_type") or "") for r in ex)
    report["exec_src"] = dict(src)

ea = load_jsonl(ROOT / "exit_audit_live.jsonl", 200000)
if not ea:
    ea = load_jsonl(ROOT / "exit_audit.jsonl", 200000)
report["exit_n"] = len(ea)
if ea:
    report["exit_keys"] = list(ea[-1].keys())
    report["exit_sample"] = {k: ea[-1].get(k) for k in list(ea[-1])[:40]}
    src = Counter(str(r.get("engine_source") or r.get("signal_type") or r.get("why") or r.get("reason") or "") for r in ea)
    report["exit_src"] = dict(src.most_common(20))

# trend continuation fires last 3d timestamps
tc = load_jsonl(ROOT / "trend_continuation_shadow.jsonl")
fired = [r for r in tc if r.get("stage") == "FIRED"]
# unique by symbol+bar
uniq = {}
for r in fired:
    uniq[(r.get("symbol"), r.get("bar_ts_ms"))] = r
report["live_trend_fired_unique"] = len(uniq)
by = Counter(s for s,_ in uniq)
report["live_trend_fired_by"] = dict(by)
# first/last fire
if fired:
    def tsof(r):
        return r.get("bar_ts_ms") or int(r.get("ts", 0) * 1000)
    fired_s = sorted(fired, key=tsof)
    report["first_fire"] = datetime.fromtimestamp(tsof(fired_s[0])/1000, TZ).isoformat()
    report["last_fire"] = datetime.fromtimestamp(tsof(fired_s[-1])/1000, TZ).isoformat()
    # focus coins
    focus = {}
    for coin in ["ETHUSDT", "SOLUSDT", "HYPEUSDT", "ENAUSDT", "BTCUSDT"]:
        xs = [r for r in fired if r.get("symbol") == coin]
        sides = Counter(r.get("side") for r in xs)
        focus[coin] = {"n": len(xs), "sides": dict(sides)}
    report["focus_fires"] = focus

# router last-3d hourly-ish from shadow (deduped)
rr = load_jsonl(ROOT / "regime_router_shadow.jsonl")
focus_r = [r for r in rr if r.get("symbol") in {"ETHUSDT", "SOLUSDT", "HYPEUSDT", "ENAUSDT"}]
seq = []
for r in focus_r:
    seq.append({
        "sym": r.get("symbol"),
        "dt": datetime.fromtimestamp(r["ts"], TZ).isoformat(),
        "regime": r.get("regime"),
        "score": r.get("score"),
        "ts": r.get("trend_strength"),
        "mr": r.get("mr_allowed"),
        "btc": r.get("btc_bias"),
        "adx": r.get("adx"),
    })
report["router_focus_seq"] = seq

OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print("wrote", OUT)
print("entry", report.get("entry_trace_n"), report.get("entry_src"))
print("exec", report.get("exec_n"), report.get("exec_src"))
print("exit", report.get("exit_n"))
print("fired unique", report.get("live_trend_fired_unique"), report.get("focus_fires"))
