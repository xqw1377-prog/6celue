import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics_compound

print("=== All 3 Coins ===")

coins = ['DOGE', 'XRP', 'BNB']
results = {}

for coin in coins:
    df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    # Try multiple configs
    best_m = None
    best_p = None
    best_wr = 0

    configs = [
        (1.0, 6.0, 0.005, 0.6, 18.0, 0.2, 6.0, 25, 3),
        (1.2, 6.0, 0.005, 0.6, 18.0, 0.2, 6.0, 25, 3),
        (1.0, 8.0, 0.005, 0.6, 18.0, 0.2, 6.0, 25, 3),
        (1.2, 8.0, 0.005, 0.6, 18.0, 0.2, 6.0, 25, 3),
        (1.4, 8.0, 0.004, 0.5, 20.0, 0.2, 5.0, 20, 3),
        (1.0, 999.0, 0.005, 0.5, 18.0, 0.2, 5.0, 20, 3),
    ]

    for p in configs:
        ol, oh, edge, vol_max, atr, trail, max_rr, cd, cf = p
        sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], ol, oh, vol_max, edge, False, False, 25.0)
        if len(sr) < 60: continue
        prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, atr, 60, trail, max_rr, cd, cf, 960, 0.0006)
        if len(prs) < 60: continue
        m = calc_metrics_compound(prs, years, 0.05)
        if not m: continue
        wr = m['wr']
        if wr > best_wr and m['max_cl'] <= 5 and m['max_dd_pct'] <= 15 and m['pf'] >= 3:
            best_wr = wr
            best_m = m
            best_p = p

    if best_m:
        print(f"{coin}: WR={best_m['wr']*100:.1f}% PF={best_m['pf']:.2f} CL={best_m['max_cl']} DD={best_m['max_dd_pct']:.1f}%  params={best_p}")
        results[coin] = (best_m, best_p)
    else:
        print(f"{coin}: No valid config found")