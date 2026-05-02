import json

with open("state_live/state.json", encoding="utf-8") as f:
    state = json.load(f)

print("=" * 70)
print("CURRENT TRADING STATUS")
print("=" * 70)

agents = state.get("agents", {})
print(f"\nTotal agents: {len(agents)}")

# Check key metrics
ready = sum(1 for a in agents.values() if a.get("ready"))
open_pos = sum(1 for a in agents.values() if a.get("position_open"))

print(f"Ready agents: {ready}")
print(f"Open positions: {open_pos}")

# Show top agents
print("\n=== AGENT STATUS (first 10) ===")
for sym in sorted(agents.keys())[:10]:
    a = agents[sym]
    ready = "R" if a.get("ready") else "-"
    pos = "O" if a.get("position_open") else "-"
    omega = a.get("omega", 0)
    reject = a.get("last_reject_reason", "")
    print(f"{sym}: {ready}{pos} omega={omega:.2f} reject={reject[:35]}")

# Check signals
signals = state.get("signals", [])
print(f"\nTotal signals: {len(signals)}")

# Recent signals
from datetime import datetime, timezone
now = datetime.now(timezone.utc).timestamp()
recent = [s for s in signals if s.get("timestamp", 0) > now - 3600]  # last hour

if recent:
    executed = sum(1 for s in recent if s.get("action", "").lower() == "executed")
    rejected = sum(1 for s in recent if s.get("action", "").lower() == "rejected")
    print(f"Last 1 hour: {len(recent)} signals ({executed} exec, {rejected} rejected)")
else:
    print("No signals in last 1 hour")

# Check trade count
trades = state.get("trades", [])
print(f"\nTotal closed trades: {len(trades)}")

# Show recent reject reasons
print("\n=== TOP REJECT REASONS (recent) ===")
from collections import Counter
reasons = Counter()
for s in recent:
    if s.get("action", "").lower() == "rejected":
        reasons[s.get("reject_reason", "Unknown")[:50]] += 1

for reason, count in reasons.most_common(10):
    print(f"  {count:3d}x: {reason}")