import json
from datetime import datetime, timezone

with open("state_live/state.json", encoding="utf-8") as f:
    state = json.load(f)

print("=" * 80)
print("ROOT CAUSE ANALYSIS: Why Live != Offline")
print("=" * 80)

# === 1. Check signals in last 24h ===
print("\n### 1. SIGNALS CHECK (last 24h) ###")
signals = state.get("signals", [])
now = datetime.now(timezone.utc).timestamp()
day_ago = now - 24 * 3600

recent_signals = [s for s in signals if s.get("timestamp", 0) > day_ago]
print(f"Total signals in last 24h: {len(recent_signals)}")

if recent_signals:
    executed = [s for s in recent_signals if s.get("action", "").lower() == "executed"]
    rejected = [s for s in recent_signals if s.get("action", "").lower() == "rejected"]
    cooldown = [s for s in recent_signals if s.get("action", "").lower() == "cooldown"]
    
    print(f"  Executed: {len(executed)}")
    print(f"  Rejected: {len(rejected)}")
    print(f"  Cooldown: {len(cooldown)}")
    
    # Top reject reasons
    reject_reasons = {}
    for s in rejected:
        reason = s.get("reject_reason", "Unknown")
        reject_reasons[reason] = reject_reasons.get(reason, 0) + 1
    
    if reject_reasons:
        print("\nTop reject reasons:")
        for reason, count in sorted(reject_reasons.items(), key=lambda x: -x[1])[:10]:
            print(f"  {count}x: {reason[:60]}")
else:
    print("[!] No signals in last 24h - this is the problem!")

# === 2. Check trades in last 24h ===
print("\n### 2. TRADES CHECK (last 24h) ###")
trades = state.get("trades", [])
recent_trades = [t for t in trades if t.get("closed_at", 0) > day_ago]
print(f"Total trades in last 24h: {len(recent_trades)}")

# === 3. Check agent status ===
print("\n### 3. AGENT STATUS ###")
agents = state.get("agents", {})
for sym in ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]:
    agent = agents.get(sym, {})
    pos = "OPEN" if agent.get("position_open") else "CLOSED"
    ready = "READY" if agent.get("ready") else "NOT_READY"
    cooldown = "CD" if agent.get("cooldown_active") else ""
    omega = agent.get("omega", 0)
    reject = agent.get("last_reject_reason", "")[:40] if agent.get("last_reject_reason") else ""
    print(f"  {sym}: {pos} {ready} {cooldown} Ω={omega:.2f} reject={reject}")

# === 4. Check BTC Master status ===
print("\n### 4. BTC MASTER STATUS ###")
from engine.alpha_override import BTCDirectionManager
try:
    master_dir = BTCDirectionManager.get_master_direction()
    ready = BTCDirectionManager.is_master_ready()
    print(f"  Master direction: {master_dir}")
    print(f"  Ready: {ready}")
except Exception as e:
    print(f"  Error: {e}")

# === 5. Check event_state ===
print("\n### 5. EVENT STATE ###")
event_state = state.get("event_state", {})
print(f"  Mode: {event_state.get('mode')}")
print(f"  Bias: {event_state.get('bias')}")
print(f"  Ready: {event_state.get('ready_to_execute')}")

# === 6. Summary ===
print("\n" + "=" * 80)
print("ROOT CAUSES")
print("=" * 80)

causes = []

# No signals in 24h
if not recent_signals:
    causes.append("1. NO SIGNALS GENERATED - Strategy not producing signals")
elif len(rejected) > len(executed) * 3:
    causes.append(f"2. TOO MANY REJECTED - {len(rejected)} rejected vs {len(executed)} executed")

# Check for common rejects
bad_rejects = ["Cooldown_Period_Active", "BTC_MASTER", "Omega_Below_Threshold", "Not_Ready"]
for reason, count in reject_reasons.items():
    for bad in bad_rejects:
        if bad in reason and count > 5:
            causes.append(f"3. HIGH REJECT COUNT - {bad}: {count}x")

if not causes:
    causes.append("No clear root cause identified")

for c in causes:
    print(f"  - {c}")

print("\n" + "=" * 80)
print("RECOMMENDATIONS")
print("=" * 80)
print("  1. Check if strategy config is being applied correctly")
print("  2. Verify signal generation logic")
print("  3. Check cooldown states across all agents")  
print("  4. Ensure backtest and live use same parameters")