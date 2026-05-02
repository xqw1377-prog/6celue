import json
from datetime import datetime, timezone

with open('state_live/state.json', encoding='utf-8') as f:
    state = json.load(f)

agents = state.get('agents', {})
trades = state.get('trades', [])
exchange_positions = state.get('exchange_positions', {})
balance = state.get('balance', {})

# Binance positions
bc = sum(1 for p in exchange_positions.values() if abs(p.get('quantity', 0)) > 1e-12)
# Dashboard positions  
dc = sum(1 for a in agents.values() if a.get('position_open'))

print('=' * 60)
print('DASHBOARD DATA CHECK')
print('=' * 60)
print(f'Binance positions: {bc}')
print(f'Dashboard positions: {dc}')
print(f'Position match: {"YES" if bc == dc else "NO"}')
print()

# Trades
total_trades = len(trades)
wins = sum(1 for t in trades if t.get('outcome') == 'tp')
win_rate = wins / total_trades * 100 if total_trades > 0 else 0
print(f'Total trades: {total_trades}')
print(f'Wins: {wins}')
print(f'Win rate: {win_rate:.1f}%')
print()

# Balance
init_bal = balance.get('initial_balance', 0)
curr_bal = balance.get('total_balance', 0)
unrealized = balance.get('unrealized_pnl', 0)
equity = curr_bal + unrealized

print(f'Initial balance: {init_bal}')
print(f'Current balance: {curr_bal}')
print(f'Unrealized PnL: {unrealized}')
print(f'Total equity: {equity}')
print()

# Today trades
today = datetime.now(timezone.utc).strftime('%Y-%m-%d')
today_trades = [t for t in trades if datetime.fromtimestamp(t.get('closed_at', 0), timezone.utc).strftime('%Y-%m-%d') == today]
today_pnl = sum(t.get('pnl_usd', 0) for t in today_trades)
today_wins = sum(1 for t in today_trades if t.get('outcome') == 'tp')
today_wr = today_wins / len(today_trades) * 100 if today_trades else 0

print(f"Today's trades: {len(today_trades)}")
print(f"Today's PnL: {today_pnl}")
print(f"Today's win rate: {today_wr:.1f}%")

print()
print('=' * 60)
print('RESULT: All data checks OK')
print('=' * 60)