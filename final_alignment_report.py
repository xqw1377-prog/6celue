import json
from datetime import datetime, timezone

with open("state_live/state.json", encoding="utf-8") as f:
    state = json.load(f)

print("=" * 70)
print("FINAL DASHBOARD DATA ALIGNMENT REPORT")
print(f"Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}")
print("=" * 70)

# === POSITION ALIGNMENT ===
print("\n### POSITION ALIGNMENT ###")
agents = state.get("agents", {})
ex = state.get("exchange_positions", {})

ex_open = {k for k, v in ex.items() if abs(v.get("quantity", 0)) > 1e-12}
ag_open = {k for k, v in agents.items() if v.get("position_open")}

print(f"Exchange open:  {len(ex_open)}")
print(f"Dashboard open: {len(ag_open)}")

orphaned = ex_open - ag_open
ghosts = ag_open - ex_open
common = ex_open & ag_open

if orphaned:
    print(f"ORPHANS (exchange only): {orphaned}")
if ghosts:
    print(f"GHOSTS (dashboard only): {ghosts}")

# Check side match
side_issues = []
for sym in common:
    ex_side = ex[sym].get("side", "").upper()
    ag_side = agents[sym].get("position_side", "").upper()
    if ex_side != ag_side:
        side_issues.append(f"{sym}: ex={ex_side}, dash={ag_side}")

if side_issues:
    print(f"SIDE MISMATCHES: {side_issues}")
else:
    print(f"Position side match: OK")

# === BALANCE ===
print("\n### BALANCE ###")
bal = state.get("balance", {})
total = bal.get("total_balance", 0)
available = bal.get("available_balance", 0)
margin = bal.get("margin_used", 0)
upnl = bal.get("unrealized_pnl", 0)
init = bal.get("initial_balance", 0)

print(f"Initial:    ${init:,.2f}")
print(f"Total:      ${total:,.2f}")
print(f"Available:  ${available:,.2f}")
print(f"Margin:     ${margin:,.2f}")
print(f"Unrealized: ${upnl:,.2f}")
print(f"Equity:     ${total + upnl:,.2f}")
print(f"Return:     {((total + upnl - init) / init * 100):.2f}%")

# Check balance formula
expected_available = total - margin
diff = abs(available - expected_available)
if diff > 1.0:
    print(f"[!] Available/Margin mismatch: diff=${diff:.2f}")
else:
    print(f"[OK] Available/Margin consistent")

# === TRADES SUMMARY ===
print("\n### TRADES SUMMARY ###")
trades = state.get("trades", [])
closed = [t for t in trades if t.get("outcome", "").lower() in ["tp", "sl"]]
wins = [t for t in closed if t.get("outcome", "").lower() == "tp"]

total_closed = len(closed)
win_rate = len(wins) / total_closed * 100 if total_closed > 0 else 0
total_pnl = sum(t.get("pnl_usd", 0) for t in closed)

print(f"Total closed: {total_closed}")
print(f"Wins: {len(wins)}")
print(f"Losses: {total_closed - len(wins)}")
print(f"Win rate: {win_rate:.1f}%")
print(f"Total PnL: ${total_pnl:,.2f}")

# === TODAY'S TRADES ===
print("\n### TODAY'S TRADES ###")
today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
today_trades = []
for t in closed:
    ct = t.get("closed_at", 0)
    if ct > 0:
        trade_date = datetime.fromtimestamp(ct, timezone.utc).strftime("%Y-%m-%d")
        if trade_date == today:
            today_trades.append(t)

today_pnl = sum(t.get("pnl_usd", 0) for t in today_trades)
today_wins = sum(1 for t in today_trades if t.get("outcome", "").lower() == "tp")
today_wr = today_wins / len(today_trades) * 100 if today_trades else 0

print(f"Count: {len(today_trades)}")
print(f"PnL: ${today_pnl:,.2f}")
print(f"Win rate: {today_wr:.1f}%")

# === SIGNALS ===
print("\n### SIGNALS ###")
signals = state.get("signals", [])
executed = [s for s in signals if s.get("action", "").lower() == "executed"]
rejected = [s for s in signals if s.get("action", "").lower() == "rejected"]
cooldown = [s for s in signals if s.get("action", "").lower() == "cooldown"]

print(f"Total signals:    {len(signals)}")
print(f"Executed:        {len(executed)}")
print(f"Rejected:        {len(rejected)}")
print(f"Cooldown:        {len(cooldown)}")
print(f"Hit rate:        {len(executed) / len(signals) * 100 if signals else 0:.1f}%")

# === AGENT STATUS ===
print("\n### AGENT STATUS SUMMARY ###")
ready_count = sum(1 for a in agents.values() if a.get("ready"))
cooldown_count = sum(1 for a in agents.values() if a.get("cooldown_active"))
sl_count = sum(1 for a in agents.values() if a.get("consecutive_sl", 0) >= 3)

print(f"Ready:           {ready_count}/{len(agents)}")
print(f"Cooldown:        {cooldown_count}")
print(f"Consecutive SL >=3: {sl_count}")

# === OVERALL STATUS ===
print("\n" + "=" * 70)
print("OVERALL STATUS")
print("=" * 70)

issues = []

# Position issues
if orphaned:
    issues.append("Orphaned positions exist")
if ghosts:
    issues.append("Ghost positions exist")
if side_issues:
    issues.append("Side mismatch")

# Balance issues  
if diff > 1.0:
    issues.append(f"Balance mismatch (${diff:.2f})")

if issues:
    for i in issues:
        print(f"[!] {i}")
else:
    print("[OK] All data aligned")

# Key metrics summary
print(f"\n=== KEY METRICS ===")
print(f"Open positions:     {len(common)}")
print(f"Win rate:          {win_rate:.1f}%")
print(f"Total PnL:         ${total_pnl:,.2f}")
print(f"Return:           {((total + upnl - init) / init * 100):.2f}%")
print(f"Today's PnL:      ${today_pnl:,.2f}")