import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics_compound

def scan100(coin):
    print(f"\n{coin}:")
    df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    best = None
    configs = [
        (1.0, 5.0, 0.003, 0.5, 15.0, 0.2, 4.0, 15, 3),
        (1.2, 5.0, 0.003, 0.5, 15.0, 0.2, 4.0, 15, 3),
        (1.4, 5.0, 0.003, 0.5, 15.0, 0.15, 4.0, 15, 3),
        (1.0, 6.0, 0.003, 0.5, 15.0, 0.2, 4.0, 15, 3),
        (1.2, 6.0, 0.003, 0.5, 15.0, 0.2, 4.0, 15, 3),
        (1.4, 6.0, 0.003, 0.5, 15.0, 0.15, 4.0, 15, 3),
        (1.0, 8.0, 0.003, 0.5, 15.0, 0.2, 4.0, 15, 3),
        (1.2, 8.0, 0.003, 0.5, 15.0, 0.2, 4.0, 15, 3),
        (1.4, 8.0, 0.003, 0.5, 15.0, 0.15, 4.0, 15, 3),
        (1.0, 999.0, 0.003, 0.5, 15.0, 0.2, 4.0, 15, 3),
        (1.2, 999.0, 0.003, 0.5, 15.0, 0.2, 4.0, 15, 3),
        (1.4, 999.0, 0.003, 0.5, 15.0, 0.15, 4.0, 15, 3),
        (1.0, 5.0, 0.004, 0.5, 18.0, 0.15, 4.0, 10, 2),
        (1.2, 5.0, 0.004, 0.5, 18.0, 0.15, 4.0, 10, 2),
        (1.4, 5.0, 0.004, 0.5, 18.0, 0.15, 4.0, 10, 2),
        (1.0, 6.0, 0.004, 0.5, 18.0, 0.15, 4.0, 10, 2),
        (1.2, 6.0, 0.004, 0.5, 18.0, 0.15, 4.0, 10, 2),
        (1.4, 6.0, 0.004, 0.5, 18.0, 0.15, 4.0, 10, 2),
        (1.0, 8.0, 0.004, 0.5, 18.0, 0.15, 4.0, 10, 2),
        (1.2, 8.0, 0.004, 0.5, 18.0, 0.15, 4.0, 10, 2),
        (1.4, 8.0, 0.004, 0.5, 18.0, 0.15, 4.0, 10, 2),
        (1.0, 999.0, 0.004, 0.5, 18.0, 0.15, 4.0, 10, 2),
        (1.2, 999.0, 0.004, 0.5, 18.0, 0.15, 4.0, 10, 2),
        (1.4, 999.0, 0.004, 0.5, 18.0, 0.15, 4.0, 10, 2),
    ]

    for p in configs:
        ol, oh, edge, vol_max, atr, trail, max_rr, cd, cf = p
        try:
            sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], ol, oh, vol_max, edge, False, False, 25.0)
            if len(sr) < 60: continue
            prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, atr, 60, trail, max_rr, cd, cf, 960, 0.0006)
            if len(prs) < 60: continue
            m = calc_metrics_compound(prs, years, 0.05)
            if not m: continue
            if m['wr'] >= 0.74:
                print(f"WR={m['wr']*100:.1f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['max_dd_pct']:.1f}%")
                if best is None or (m['pf'] > best['pf'] and m['max_cl'] <= best['max_cl'] and m['max_dd_pct'] < best['max_dd_pct']):
                    best = m
                    bp = p
        except:
            pass

    if best:
        print(f"BEST: WR={best['wr']*100:.1f}% PF={best['pf']:.2f} CL={best['max_cl']} DD={best['max_dd_pct']:.1f}%")
    else:
        print("No WR>=74% found")

for coin in ['BNB', 'DOGE', 'XRP']:
    scan100(coin)