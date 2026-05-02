#!/usr/bin/env python3
from compare_all_24 import COINS, run_backtest

print("=" * 60)
print("验证恢复后的配置")
print("=" * 60)
for coin in COINS:
    try:
        m = run_backtest(coin)
        print(f"{coin}: Ann={m['ann_pct']:.0f}%, DD={m['dd_pct']:.1f}%, PF={m['pf']:.2f}")
    except Exception as e:
        print(f"{coin}: ERROR - {e}")
print("=" * 60)