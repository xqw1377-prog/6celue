#!/usr/bin/env python3
"""优化 7 个问题币种"""
import json
import random
import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics

coins = ['OP', 'ORDI', 'AAVE', 'BNB', 'BTC', 'ETH', 'SOL']

for coin in coins:
    random.seed(1234)
    df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    
    best_m, best_p = None, None
    for _ in range(8000):
        ol = random.choice([0.5, 0.7, 0.8, 0.9, 1.0, 1.2, 1.4, 1.6, 1.8, 2.0])
        oh = random.choice([3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 12.0, 999.0])
        edge = random.choice([0.003, 0.004, 0.005, 0.006, 0.007, 0.008, 0.009, 0.01])
        vol_max = random.choice([0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8])
        atr = random.choice([12, 14, 16, 18, 20, 22, 25, 28, 30, 35, 40])
        trail = random.choice([0.12, 0.15, 0.18, 0.2, 0.22, 0.25, 0.28, 0.3, 0.35])
        max_rr = random.choice([2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 6.0, 7.0, 8.0])
        cd = random.choice([5, 8, 10, 15, 20, 25, 30, 40, 50])
        cf = random.choice([1, 2, 3, 4, 5, 6, 7, 8])
        mh = random.choice([480, 720, 960, 1200, 1440, 1800, 2160, 2400])
        
        sr, ss = gen_signals(
            ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'],
            ind['kappa_mom5'], ind['c'], ind.get('adx'), ind.get('pdi'), ind.get('mdi'),
            ol, oh, vol_max, edge, random.choice([False, True]), False, 25.0
        )
        if len(sr) < 30:
            continue
        prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, atr, 60, trail, max_rr, cd, cf, mh, 0.0006)
        if len(prs) < 30:
            continue
        m = calc_metrics(prs, years, 0.05)
        if not m:
            continue
        if best_m is None or m['ann_pct'] > best_m['ann_pct']:
            best_m = m
            best_p = {'omega': [ol, oh], 'edge': edge, 'vol_max': vol_max, 'atr': atr, 'trail': trail, 'max_rr': max_rr, 'cd': cd, 'cf': cf, 'mh': mh}
    
    if best_m:
        print(f"{coin}: Ann={best_m['ann_pct']:.0f}%, DD={best_m['dd_pct']:.1f}%, PF={best_m['pf']:.2f}, WR={best_m['wr']*100:.1f}%")
        print(f"  Params: {best_p}")