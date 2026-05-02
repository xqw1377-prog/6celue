#!/usr/bin/env python3
from run_8coins_backtest import run_backtest
coins = ['AVAX', 'WLD', 'OP', 'TIA', 'RENDER', 'BCH', 'TAO', 'NEAR', 'BNB', 'BTC']
print("=" * 60)
for c in coins:
    m = run_backtest(c)
    if m:
        print(f"{c}: Ann={m['ann_pct']:.0f}%, DD={m['dd_pct']:.1f}%, PF={m['pf']:.2f}, WR={m['wr']*100:.1f}%")
print("=" * 60)