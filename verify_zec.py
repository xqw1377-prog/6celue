#!/usr/bin/env python3
"""验证 ZEC 策略"""
import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics

df = pl.read_parquet("data/zec_futures_3m_4y.parquet")
ind = precompute(df)
years = len(df) / (365.25 * 24 * 20)

omega_lo = 2.0
omega_hi = 4.0
edge = 0.004
vol_max = 0.2
atr_sl = 40.0
trail = 0.4
max_rr = 2.0
cooldown = 45
confirm = 6
max_hold = 1920

sr, ss = gen_signals(
    ind["omega"], ind["is_event"], ind["vol_ratio"],
    ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"],
    ind["c"], ind["adx"], ind["pdi"], ind["mdi"],
    omega_lo, omega_hi, vol_max, edge, False, False, 25.0,
)

prs = bt_v4(
    ind["h"], ind["lo"], ind["c"], ind["o"],
    sr, ss, atr_sl, 60, trail, max_rr,
    cooldown, confirm, max_hold, 0.0006,
)

m = calc_metrics(prs, years, 0.05)
print(f"ZEC 回测结果:")
print(f"  WR: {m['wr']*100:.1f}%")
print(f"  PF: {m['pf']:.2f}")
print(f"  CL: {m['max_cl']}")
print(f"  DD: {m['dd_pct']:.1f}%")
print(f"  n_yr: {m['n_yr']:.0f}")
print(f"  ann: {m['ann_pct']:.0f}%")
print(f"  总交易: {len(prs)}")