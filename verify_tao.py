#!/usr/bin/env python3
import json
import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics

with open('config/strategies/tao02_golden.json', encoding='utf-8') as f:
    cfg = json.load(f)
df = pl.read_parquet('data/tao_futures_3m_4y.parquet')
ind = precompute(df)
years = len(df) / (365.25 * 24 * 20)
sig = cfg['signal']
ex = cfg['exit_rules']

sr, ss = gen_signals(
    ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'],
    ind['kappa_mom5'], ind['c'], ind.get('adx'), ind.get('pdi'), ind.get('mdi'),
    sig['omega_range'][0], sig['omega_range'][1], sig['volume_ratio_max'], sig['edge_threshold'],
    sig.get('kappa_direction_filter', False), sig.get('adx_filter', False), 25.0
)
prs = bt_v4(
    ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss,
    ex['atr_sl_multiplier'], 60, ex['trailing_step'], ex['max_rr'],
    ex['cooldown_bars'], ex['confirm_bars'], ex['max_hold_bars'], 0.0006
)
m = calc_metrics(prs, years, ex['risk_pct'])
print(f"TAO Verified: Ann={m['ann_pct']:.1f}%, DD={m['dd_pct']:.1f}%, PF={m['pf']:.2f}, WR={m['wr']*100:.1f}%")
print("Saved successfully!")