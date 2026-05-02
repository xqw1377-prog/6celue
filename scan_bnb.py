#!/usr/bin/env python3
import json, random
import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics

random.seed(777)
df = pl.read_parquet('data/bnb_futures_3m_4y.parquet')
ind = precompute(df)
years = len(df) / (365.25 * 24 * 20)
cost = 0.0006

best_m, best_p = None, None
for _ in range(3000):
    ol = random.choice([0.8, 0.9, 1.0, 1.2, 1.4, 1.6])
    oh = random.choice([4.0, 5.0, 6.0, 7.0, 8.0])
    edge = random.choice([0.003, 0.004, 0.005, 0.006])
    vol_max = random.choice([0.3, 0.4, 0.5, 0.6])
    atr = random.choice([18, 20, 22, 25, 28, 30])
    trail = random.choice([0.2, 0.22, 0.25, 0.28, 0.3])
    max_rr = random.choice([4.0, 5.0, 6.0, 7.0, 8.0])
    cd = random.choice([10, 15, 20, 25, 30])
    cf = random.choice([3, 4, 5, 6])
    mh = random.choice([1440, 1800, 2160, 2400])
    
    sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind.get('adx'), ind.get('pdi'), ind.get('mdi'), ol, oh, vol_max, edge, False, False, 25.0)
    if len(sr) < 50:
        continue
    prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, atr, 60, trail, max_rr, cd, cf, mh, cost)
    if len(prs) < 50:
        continue
    m = calc_metrics(prs, years, 0.05)
    if not m:
        continue
    if m['dd_pct'] > 8:
        continue
    if m['wr'] < 0.74:
        continue
    if best_m is None or m['ann_pct'] > best_m['ann_pct']:
        best_m = m
        best_p = {'omega': [ol, oh], 'edge': edge, 'vol_max': vol_max, 'atr': atr, 'trail': trail, 'max_rr': max_rr, 'cd': cd, 'cf': cf}

print(f"BNB Best: Ann={best_m['ann_pct']:.1f}%, DD={best_m['dd_pct']:.1f}%, PF={best_m['pf']:.2f}, WR={best_m['wr']*100:.1f}%")
print(f"Params: {best_p}")