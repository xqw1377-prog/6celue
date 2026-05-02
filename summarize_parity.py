import json

with open("docs/baselines/live_vs_offline_strict_24h.json", encoding="utf-8") as f:
    d = json.load(f)

print("=" * 70)
print("LIVE vs OFFLINE PARITY CHECK RESULTS")
print("=" * 70)

s = d["summary"]
print(f"\n### SUMMARY ###")
print(f"Symbols analyzed:  {s['symbols']}")
print(f"Live V5 trades:   {s['live_v5_trades']}")
print(f"Live exchange:    {s['live_exchange_trades']} (WR={s['live_exchange_wr_pct']}%)")
print(f"Offline trades:   {s['offline_trades']} (WR={s['offline_wr_pct']}%)")
print(f"WR gap:           {s['wr_gap_pp_offline_minus_exchange']:.1f}pp")
print(f"Strict matched:   {s['strict_linked_matched']}")
print(f"Matched trades:   {s['matched_trades']}")
print(f"Unmatched exch:   {s['unmatched_exchange_trades']}")
print(f"Unmatched offline: {s['unmatched_offline_trades']}")
print(f"Duplicate rejects: {s['duplicate_open_rejects']}")

print(f"\n### PER-SYMBOL (first 10) ###")
for r in d["rows"][:10]:
    live = r["live"]["trades"]
    offline = r["offline"]["trades"]
    exchange = r["live"]["exchange_trades"]
    diff = offline - exchange if offline is not None and exchange is not None else "N/A"
    
    reject = r["live"]["top_reject_reasons"][0] if r["live"]["top_reject_reasons"] else ("N/A", 0)
    print(f"{r['symbol']:12s}: live={live:2d} offline={offline if offline else 0:2d} exchange={exchange if exchange else 0:2d} | reject={reject[1]}x {reject[0][:30]}")

print(f"\n### GATE ANALYSIS ###")
all_rejects = {}
for r in d["rows"]:
    for reason, count in r["live"]["top_reject_reasons"]:
        all_rejects[reason] = all_rejects.get(reason, 0) + count

for reason, count in sorted(all_rejects.items(), key=lambda x: -x[1])[:10]:
    print(f"  {count:3d}x: {reason[:50]}")

print(f"\n### ACCEPTANCE CRITERIA ###")
criteria = [
    ("strict_linked_matched > 0", s["strict_linked_matched"] > 0),
    ("unmatched_exchange_trades == 0", s["unmatched_exchange_trades"] == 0),
    ("unmatched_offline_trades == 0", s["unmatched_offline_trades"] == 0),
]

all_pass = True
for desc, passed in criteria:
    status = "[OK]" if passed else "[FAIL]"
    if not passed:
        all_pass = False
    print(f"  {status} {desc}")

print(f"\n{'PASS' if all_pass else 'FAIL'}")