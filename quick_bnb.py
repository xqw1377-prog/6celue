import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics_compound

print("=== BNB Quick ===")
df = pl.read_parquet('data/bnb_futures_3m_4y.parquet')
ind = precompute(df)
years = len(df) / (365.25 * 24 * 20)

best_m = None
configs = [
    (1.0, 5.0, 0.004, 0.3, 25.0, 0.3, 4.0, 20, 4),
    (1.2, 5.0, 0.004, 0.3, 25.0, 0.3, 4.0, 20, 4),
    (1.4, 4.0, 0.004, 0.3, 25.0, 0.3, 4.0, 25, 4),
    (1.0, 6.0, 0.005, 0.3, 25.0, 0.25, 4.0, 20, 4),
    (1.2, 6.0, 0.005, 0.3, 22.0, 0.25, 4.0, 20, 4),
    (1.0, 8.0, 0.004, 0.3, 25.0, 0.3, 4.0, 25, 4),
    (1.2, 8.0, 0.004, 0.3, 25.0, 0.3, 5.0, 20, 4),
    (1.4, 8.0, 0.005, 0.3, 25.0, 0.3, 5.0, 20, 3),
    (1.0, 999.0, 0.004, 0.3, 25.0, 0.3, 4.0, 20, 4),
    (1.2, 999.0, 0.005, 0.3, 25.0, 0.25, 4.0, 20, 4),
]

for p in configs:
    ol, oh, edge, vol_max, atr, trail, max_rr, cd, cf = p
    sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], ol, oh, vol_max, edge, False, False, 25.0)
    if len(sr) < 60: continue
    prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, atr, 60, trail, max_rr, cd, cf, 960, 0.0006)
    if len(prs) < 60: continue
    m = calc_metrics_compound(prs, years, 0.05)
    if not m: continue
    wr, pf, cl, dd = m['wr'], m['pf'], m['max_cl'], m['max_dd_pct']
    print(f"WR={wr*100:.1f}% PF={pf:.2f} CL={cl} DD={dd:.1f}% omega=[{ol},{oh}]")
    if cl <= 5 and dd <= 12 and pf >= 3:
        if best_m is None or wr > best_m['wr']:
            best_m = m
            best_p = p

if best_m:
    print(f"\nBEST: WR={best_m['wr']*100:.1f}% PF={best_m['pf']:.2f} CL={best_m['max_cl']} DD={best_m['max_dd_pct']:.1f}%")
    print(f"Params: {best_p}")