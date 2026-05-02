import json
from collections import Counter

d = json.load(open('outputs/4y_portfolio/conservative_12coin_20260426_105211/report.json', encoding='utf-8'))
events = d.get('events', [])

syms = Counter(e.get('symbol', '?') for e in events)
print('Events by symbol:', dict(syms))

types = Counter(e.get('event', '?') for e in events)
print('Event types:', dict(types))

print('\nby_symbol from strategy_chain report:')
for s in d.get('by_symbol', []):
    print(f"  {s['symbol']:<12} executed={s['executed_opens']:>3} rejected={s['rejected_opens']:>3} closes={s['close_events']:>3} pnl=${s['realized_pnl_usd']:.2f}")
