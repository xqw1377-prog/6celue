import json
import time

with open("state_live/state.json", encoding="utf-8") as f:
    state = json.load(f)

trades = [t for t in state.get("trades", []) if t.get("closed_at", 0) > 0]

print("=" * 70)
print("TRADES BY DAY")
print("=" * 70)

# Group by day
days = {}
for t in trades:
    day = int(t.get("closed_at", 0) // 86400)
    if day not in days:
        days[day] = []
    days[day].append(t)

# Print last 7 days
for day_key in sorted(days.keys())[-7:]:
    day_trades = days[day_key]
    day_pnl = sum(t.get("pnl_usd", 0) for t in day_trades)
    day_ts = day_key * 86400
    day_str = time.strftime("%Y-%m-%d", time.localtime(day_ts))
    wins = sum(1 for t in day_trades if t.get("outcome", "").lower() == "tp")
    print(f"{day_str}: {len(day_trades)} trades, PnL=${day_pnl:.2f}, WR={wins}/{len(day_trades)}")

# Total
print("\n=== TOTAL ===")
total_pnl = sum(t.get("pnl_usd", 0) for t in trades)
wins = sum(1 for t in trades if t.get("outcome", "").lower() == "tp")
print(f"Total: {len(trades)} trades, PnL=${total_pnl:.2f}, WR={wins}/{len(trades)}")

# === Check recent trades vs executed signals ===
print("\n=== RECENT 10 TRADES ===")
recent = sorted(trades, key=lambda x: x.get("closed_at", 0), reverse=True)[:10]
for t in recent:
    ts = t.get("closed_at", 0)
    print(f"  {t.get('symbol')}: {t.get('side')} {t.get('outcome')} PnL=${t.get('pnl_usd', 0):.2f} @ {time.strftime('%m-%d %H:%M', time.localtime(ts))}")

# === EXECUTION PARITY CHECK ===
print("\n=== EXECUTION PARITY CHECK ===")

# Get signals with timestamps
signals = state.get("signals", [])
executed_signals = [s for s in signals if s.get("action", "").lower() == "executed"]

# Match signals to trades
matched = 0
unmatched_exec = []

for sig in executed_signals:
    sym = sig.get("symbol", "")
    sig_ts = sig.get("timestamp", 0)
    
    # Find matching trade (same symbol, within 5 min)
    match = None
    for t in trades:
        if t.get("symbol", "") == sym:
            open_ts = t.get("opened_at", 0)
            if open_ts > 0 and abs(open_ts - sig_ts) < 300:
                match = t
                break
    
    if match:
        matched += 1
    else:
        unmatched_exec.append(sig.get("signal_id", ""))

print(f"Executed signals: {len(executed_signals)}")
print(f"Matched to trades: {matched}")
print(f"Unmatched: {len(unmatched_exec)}")

if unmatched_exec:
    print("\n[!] UNMATCHED EXECUTED SIGNALS:")
    for sid in unmatched_exec[:5]:
        for sig in executed_signals:
            if sig.get("signal_id") == sid:
                print(f"  {sig.get('symbol')}: {sig.get('signal_type')} ts={sig.get('timestamp')}")
                break