import json
with open('state_live/state.json', encoding='utf-8') as f:
    state = json.load(f)

print('='*60)
print('All live trades and their times')
print('='*60)

for sym, agent in state['agents'].items():
    trades = agent.get('trade_history', [])
    if not trades:
        continue
    
    print(f'{sym}: {len(trades)} trades')
    for t in trades[:5]:
        closed = t.get('closed_at', 0)
        # convert to datetime
        from datetime import datetime, timezone
        dt = datetime.fromtimestamp(closed, tz=timezone.utc) if closed else 'N/A'
        print(f'  closed={dt}, side={t.get("side")}, pnl_r={t.get("pnl_r")}')