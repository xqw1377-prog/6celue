import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics_compound

def quick_optimize(coin, target_wr=0.75):
    print(f"\n=== {coin} ===")
    df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    best_m = None
    best_p = None

    # Focused search space
    configs = [
        (1.2, 8.0, 0.005, 0.6, 18.0, 0.2, 6.0, 25, 3),
        (1.4, 8.0, 0.005, 0.6, 18.0, 0.2, 6.0, 25, 3),
        (1.0, 8.0, 0.004, 0.6, 18.0, 0.2, 6.0, 25, 3),
        (1.2, 6.0, 0.005, 0.5, 20.0, 0.2, 5.0, 20, 3),
        (1.4, 5.0, 0.004, 0.5, 20.0, 0.25, 5.0, 20, 4),
        (1.0, 999.0, 0.005, 0.5, 18.0, 0.2, 5.0, 20, 3),
        (1.2, 999.0, 0.005, 0.6, 18.0, 0.2, 6.0, 25, 3),
        (1.4, 999.0, 0.004, 0.5, 20.0, 0.2, 5.0, 25, 3),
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
        if cl > 5 or dd > 15 or pf < 3: continue
        print(f"WR={wr*100:.1f}% PF={pf:.2f} CL={cl} DD={dd:.1f}% omega=[{ol},{oh}] edge={edge} atr={atr}")
        if best_m is None or m['wr'] > best_m['wr']:
            best_m = m
            best_p = p

    if best_m:
        print(f"BEST: WR={best_m['wr']*100:.1f}% PF={best_m['pf']:.2f} CL={best_m['max_cl']} DD={best_m['max_dd_pct']:.1f}%")
    return best_p, best_m

for coin in ['DOGE', 'XRP', 'BNB']:
    quick_optimize(coin)