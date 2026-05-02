import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics_compound

print("=== TIA DD Optimization ===")
df = pl.read_parquet('data/tia_futures_3m_4y.parquet')
ind = precompute(df)
years = len(df) / (365.25 * 24 * 20)

best_m = None
best_p = None

for atr in [12.0, 15.0, 18.0, 20.0, 22.0, 25.0]:
    for trail in [0.2, 0.25, 0.3, 0.4, 0.5]:
        for max_rr in [3.0, 4.0, 5.0, 6.0]:
            for cd in [10, 15, 20, 25]:
                sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], 1.6, 5.0, 0.6, 0.007, True, False, 25.0)
                prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, atr, 60, trail, max_rr, cd, 1, 960, 0.0006)
                m = calc_metrics_compound(prs, years, 0.05)
                if m and m['wr'] >= 0.72 and m['max_cl'] <= 5:
                    if best_m is None or m['max_dd_pct'] < best_m['max_dd_pct']:
                        best_m = m
                        best_p = (atr, trail, max_rr, cd)
                        print(f"TIA: WR={m['wr']*100:.1f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['max_dd_pct']:.1f}%")

if best_m:
    print(f"TIA best params: atr={best_p[0]}, trail={best_p[1]}, max_rr={best_p[2]}, cooldown={best_p[3]}")
    print(f"TIA best: WR={best_m['wr']*100:.1f}% PF={best_m['pf']:.2f} CL={best_m['max_cl']} DD={best_m['max_dd_pct']:.1f}%")
else:
    print("TIA: No valid params found")

print("\n=== RENDER DD Optimization ===")
df = pl.read_parquet('data/render_futures_3m_4y.parquet')
ind = precompute(df)
years = len(df) / (365.25 * 24 * 20)

best_m = None
best_p = None

for atr in [12.0, 15.0, 18.0, 20.0, 22.0, 25.0]:
    for trail in [0.2, 0.25, 0.3, 0.4, 0.5]:
        for max_rr in [3.0, 4.0, 5.0, 6.0]:
            for cd in [10, 15, 20, 25]:
                sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], 1.0, 999.0, 0.6, 0.01, False, False, 25.0)
                prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, atr, 60, trail, max_rr, cd, 1, 960, 0.0006)
                m = calc_metrics_compound(prs, years, 0.05)
                if m and m['wr'] >= 0.74 and m['max_cl'] <= 5:
                    if best_m is None or m['max_dd_pct'] < best_m['max_dd_pct']:
                        best_m = m
                        best_p = (atr, trail, max_rr, cd)
                        print(f"RENDER: WR={m['wr']*100:.1f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['max_dd_pct']:.1f}%")

if best_m:
    print(f"RENDER best params: atr={best_p[0]}, trail={best_p[1]}, max_rr={best_p[2]}, cooldown={best_p[3]}")
    print(f"RENDER best: WR={best_m['wr']*100:.1f}% PF={best_m['pf']:.2f} CL={best_m['max_cl']} DD={best_m['max_dd_pct']:.1f}%")
else:
    print("RENDER: No valid params found")