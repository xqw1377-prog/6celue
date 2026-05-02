import json
import time
from datetime import datetime, timezone, timedelta

with open("state_live/state.json", encoding="utf-8") as f:
    state = json.load(f)

print("=" * 80)
print("LIVE vs OFFLINE GAP ANALYSIS")
print("=" * 80)

# Latest offline results (just run manually)
print("\n### OFFLINE BACKTEST (just ran) ###")
offline_results = {
    "BTCUSDT": {"n_trades": 843, "wr": 0.7378, "total_R": 127.75},
    "ETHUSDT": {"n_trades": 656, "wr": 0.7668, "total_R": 68.78},
}

# Live results
trades = state.get("trades", [])
agents = state.get("agents", {})

print("\n### LIVE RESULTS ###")
live_by_symbol = {}
for t in trades:
    sym = t.get("symbol", "")
    if sym not in live_by_symbol:
        live_by_symbol[sym] = {"count": 0, "wins": 0, "pnl": 0}
    live_by_symbol[sym]["count"] += 1
    if t.get("outcome", "").lower() == "tp":
        live_by_symbol[sym]["wins"] += 1
    live_by_symbol[sym]["pnl"] += t.get("pnl_usd", 0)

for sym, data in sorted(live_by_symbol.items())[:10]:
    print(f"  {sym}: {data['count']} trades, {data['wins']} wins, PnL=${data['pnl']:.2f}")

# === WHY THE GAP? ===
print("\n" + "=" * 80)
print("ROOT CAUSE: WHY LIVE << OFFLINE")
print("=" * 80)

# 1. Check signals in recent hours
print("\n### 1. SIGNAL GENERATION ###")
signals = state.get("signals", [])
now = datetime.now(timezone.utc).timestamp()
recent_signals = [s for s in signals if s.get("timestamp", 0) > now - 24*3600]

print(f"Signals in last 24h: {len(recent_signals)}")

# Count executed vs rejected
executed = sum(1 for s in recent_signals if s.get("action", "").lower() == "executed")
rejected = sum(1 for s in recent_signals if s.get("action", "").lower() == "rejected")
print(f"  Executed: {executed}")
print(f"  Rejected: {rejected}")
print(f"  Hit rate: {executed/(executed+rejected)*100:.1f}%")

# 2. Why rejected?
print("\n### 2. WHY SIGNALS REJECTED ###")
reject_reasons = {}
for s in recent_signals:
    if s.get("action", "").lower() == "rejected":
        reason = s.get("reject_reason", "Unknown")[:50]
        reject_reasons[reason] = reject_reasons.get(reason, 0) + 1

for reason, count in sorted(reject_reasons.items(), key=lambda x: -x[1])[:10]:
    print(f"  {count:4d}x: {reason}")

# 3. Check agent status
print("\n### 3. AGENT STATUS ###")
for sym in ["BTCUSDT", "ETHUSDT", "SOLUSDT"]:
    agent = agents.get(sym, {})
    if not agent:
        continue
    
    ready = "READY" if agent.get("ready") else "NOT_READY"
    cooldown = "CD" if agent.get("cooldown_active") else ""
    omega = agent.get("omega", 0)
    reject = agent.get("last_reject_reason", "")[:40] if agent.get("last_reject_reason") else "none"
    print(f"  {sym}: {ready} {cooldown} omega={omega:.2f}")
    print(f"           reject='{reject}'")

# 4. Check global risk limits
print("\n### 4. GLOBAL RISK STATUS ###")
global_risk = state.get("global_risk", {})
print(f"  Global risk: {global_risk}")

# 5. Check trading zone / universe
print("\n### 5. TRADING ZONE / UNIVERSE ###")
daily_universe = state.get("daily_universe", {})
print(f"  Universe enabled: {daily_universe.get('enabled')}")
print(f"  Top N: {daily_universe.get('top_n')}")
print(f"  Trade zone symbols: {len(daily_universe.get('trade_zone_symbols', []))}")

# === SUMMARY ===
print("\n" + "=" * 80)
print("CONCLUSIONS")
print("=" * 80)

gaps = []

# Check for universe filtering
if daily_universe.get("enabled"):
    gaps.append("Trading universe filtering is enabled - only Top-N can trade")

# Check for high rejections
if rejected > executed * 2:
    gaps.append(f"Too many rejections: {rejected} rejected vs {executed} executed")

# Check for BTC master gating
if any("BTC_MASTER" in r for r in reject_reasons):
    gaps.append("BTC_MASTER gating is blocking signals")

# Check for cooldown
if any("Cooldown" in r for r in reject_reasons):
    gaps.append("Cooldown periods blocking signals")

# Check for global risk
if reject_reasons.get("GlobalRiskManager"):
    gaps.append("Global risk manager blocking signals")

if gaps:
    print("\nIdentified gaps:")
    for g in gaps:
        print(f"  - {g}")
else:
    print("\nNo clear gaps identified - issue may be strategy config differences")