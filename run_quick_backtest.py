#!/usr/bin/env python3
"""快速回测 8 个币种"""
import sys
from run_8coins_backtest import run_backtest

coins = ['XMR', 'SUI', 'FET', 'ORDI', 'SOL', 'ETH', 'XRP', 'LTC']
print("="*80)
print(f"{'Coin':<8} {'Ann%':<8} {'DD%':<8} {'#Trades':<10} {'DD_R':<8} {'PF':<8}")
print("="*80)
for coin in coins:
    m = run_backtest(coin)
    if m:
        ann = m.get('ann_pct', 0)
        dd = m.get('dd_pct', 0)
        trades = m.get('n_trades', 0)
        pf = m.get('pf', 0)
        dd_r = m.get('max_dd_R', 0)
        print(f"{coin:<8} {ann:<8.1f} {dd:<8.1f} {trades:<10} {dd_r:<8.1f} {pf:<8.2f}")
    else:
        print(f"{coin:<8} FAILED")
    sys.stdout.flush()
print("="*80)