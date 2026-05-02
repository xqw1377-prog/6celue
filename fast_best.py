import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics_compound

def fast_best(coin):
    print(f"\n{coin}:")
    df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    best = None

    # Quick scan
    for ol in [1.0, 1.2, 1.4]:
        for oh in [6.0, 8.0]:
            for edge in [0.004, 0.005]:
                for atr in [18.0, 20.0]:
                    sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], ol, oh, 0.5, edge, False, False, 25.0)
                    if len(sr) < 60: continue
                    prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, atr, 60, 0.2, 5.0, 20, 3, 960, 0.0006)
                    if len(prs) < 60: continue
                    m = calc_metrics_compound(prs, years, 0.05)
                    if m and m['wr'] >= 0.74 and m['max_cl'] <= 4:
                        if best is None or (m['pf'] > best['pf'] and m['max_dd_pct'] < best['max_dd_pct']):
                            best = m
                            bp = (ol, oh, edge, atr)

    if best:
        print(f"WR={best['wr']*100:.1f}% PF={best['pf']:.2f} CL={best['max_cl']} DD={best['max_dd_pct']:.1f}%")
        return best, bp
    print("No good config found")
    return None, None

for coin in ['BNB', 'DOGE', 'XRP']:
    fast_best(coin)