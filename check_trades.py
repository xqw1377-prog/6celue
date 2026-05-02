import json

with open('C:/Users/xqw13/6celue_v5/data/dashboard_state_dev/state.json', 'r') as f:
    d = json.load(f)

print("="*60)
print("Trade Data Detailed Check")
print("="*60)

if 'trades' not in d:
    print("No trades key found")
    exit()

trades = d['trades']
print(f"Total trades: {len(trades)}")

# Show first 5 trades
print("\n--- First 10 Trades ---")
for i, t in enumerate(trades[:10]):
    print(f"Trade {i}:")
    print(f"  coin: {t.get('coin')}")
    print(f"  side: {t.get('side')}")
    print(f"  entry: {t.get('entry_price')}")
    print(f"  exit: {t.get('close_price')}")
    print(f"  pnl_r: {t.get('pnl_r')}")
    print(f"  exit_reason: {t.get('exit_reason')}")
    print()

# Check exit_reason distribution
print("--- Exit Reason Distribution ---")
exit_reasons = {}
for t in trades:
    er = t.get('exit_reason', 'unknown')
    exit_reasons[er] = exit_reasons.get(er, 0) + 1

for reason, count in sorted(exit_reasons.items(), key=lambda x: -x[1]):
    print(f"  {reason}: {count}")

# Check for trades with exit_price = 0
trades_no_exit = [t for t in trades if t.get('close_price', 0) == 0]
print(f"\n--- Trades with close_price=0: {len(trades_no_exit)} ---")

# Check win/loss calculation
print("\n--- Win/Loss Check ---")
wins = [t for t in trades if t.get('pnl_r', 0) > 0]
losses = [t for t in trades if t.get('pnl_r', 0) < 0]
no_result = [t for t in trades if t.get('pnl_r', 0) == 0]

print(f"Wins: {len(wins)}")
print(f"Losses: {len(losses)}")
print(f"No result (pnl_r=0): {len(no_result)}")

# Check total PnL
total_pnl = sum(t.get('pnl_r', 0) for t in trades)
print(f"\nTotal PnL (R): {total_pnl:.2f}")

# Check side format
print("\n--- Side Format Check ---")
sides = set(t.get('side', '') for t in trades)
print(f"Unique sides found: {sides}")
print("Expected: LONG or SHORT")

# Check timestamp ordering
print("\n--- Timestamp Check ---")
timestamps = [t.get('timestamp', 0) for t in trades if 'timestamp' in t]
if timestamps:
    print(f"First trade: {min(timestamps)}")
    print(f"Last trade: {max(timestamps)}")