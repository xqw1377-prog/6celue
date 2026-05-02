"""Break down signals in last 24h by action + side + reject_reason."""
import json, time
from collections import Counter
from pathlib import Path

STATE = Path("state_live/state.json")
data = json.loads(STATE.read_text(encoding="utf-8"))
now = time.time()
t_from = now - 24 * 3600

sigs = [s for s in data.get("signals", []) if float(s.get("timestamp") or 0) >= t_from]

by_action = Counter()
by_action_side = Counter()
rej_reasons = Counter()
filt_reasons = Counter()
rej_reasons_long = Counter()
rej_reasons_short = Counter()

for s in sigs:
    action = str(s.get("action") or "")
    side = str(s.get("side") or "").upper()
    reason = str(s.get("reject_reason") or "").strip()
    by_action[action] += 1
    by_action_side[(action, side)] += 1
    if action == "rejected":
        key = reason.split("|")[0].strip()[:80] or "(empty)"
        rej_reasons[key] += 1
        if side == "LONG":
            rej_reasons_long[key] += 1
        elif side == "SHORT":
            rej_reasons_short[key] += 1
    elif action == "filtered":
        key = reason.split("|")[0].strip()[:80] or "(empty)"
        filt_reasons[key] += 1

print(f"total signals 24h: {len(sigs)}")
print(f"by action: {dict(by_action)}")
print()
print("by (action, side):")
for (a, sd), n in sorted(by_action_side.items(), key=lambda x: -x[1]):
    print(f"  {a:<10} {sd:<6} {n}")
print()
print("-- rejected: top reasons (all) --")
for r, n in rej_reasons.most_common(25):
    print(f"  {n:>4}  {r}")
print()
print("-- rejected (LONG only) --")
for r, n in rej_reasons_long.most_common(15):
    print(f"  {n:>4}  {r}")
print()
print("-- rejected (SHORT only) --")
for r, n in rej_reasons_short.most_common(15):
    print(f"  {n:>4}  {r}")
print()
print("-- filtered: top reasons --")
for r, n in filt_reasons.most_common(25):
    print(f"  {n:>4}  {r}")
