import json

with open('state_live/state.json', encoding='utf-8') as f:
    state = json.load(f)

trades = state.get('trades', [])
balance = state.get('balance', {})
agents = state.get('agents', {})

print(chr(61)*60)
print('Current Data')
print(chr(61)*60)
wins = 0
for t in trades:
    if t.get('outcome') == 'tp':
        wins += 1
print(f'Trades: {len(trades)}')
print(f'Wins: {wins}')
print(f'Initial: {balance.get("initial_balance")}')
print(f'Current: {balance.get("total_balance")}')
positions = 0
for a in agents.values():
    if a.get('position_open'):
        positions += 1
print(f'Positions: {positions}')
print()

# Get current balance
current_balance = balance.get('total_balance', 0)

# Reset trades
state['trades'] = []

# Reset winning_trades in agents
for agent in agents.values():
    agent['total_trades'] = 0
    agent['winning_trades'] = 0

# Reset balance
state['balance']['initial_balance'] = current_balance
state['balance']['total_balance'] = current_balance

# Save
with open('state_live/state.json', 'w', encoding='utf-8') as f:
    json.dump(state, f, indent=2)

print(chr(61)*60)
print('Reset Complete')
print(chr(61)*60)
print(f'Trades: 0')
print(f'Initial: {current_balance}')
print('Positions: preserved')