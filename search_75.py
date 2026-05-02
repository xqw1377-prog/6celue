import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics_compound

def search_75(coin):
    print(f"\n=== {coin} ===")
    df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    best = None
    bp = None

    # Wide search
    for ol in [1.0, 1.2, 1.4]:
        for oh in [6.0, 8.0, 999.0]:
            for edge in [0.004, 0.005]:
                for vol_max in [0.5, 0.6]:
                    for atr in [18.0, 20.0]:
                        for cd in [20, 25, 30]:
                            for cf in [3, 4]:
                                sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], ol, oh, vol_max, edge, False, False, 25.0)
                                if len(sr) < 60: continue
                                prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, atr, 60, 0.2, 6.0, cd, cf, 960, 0.0006)
                                if len(prs) < 60: continue
                                m = calc_metrics_compound(prs, years, 0.05)
                                if not m: continue
                                if m['max_cl'] <= 5 and m['max_dd_pct'] <= 15 and m['pf'] >= 3:
                                    if best is None or m['wr'] > best['wr']:
                                        best = m
                                        bp = (ol, oh, edge, vol_max, atr, cd, cf)

    if best:
        print(f"BEST: WR={best['wr']*100:.1f}% PF={best['pf']:.2f} CL={best['max_cl']} DD={best['max_dd_pct']:.1f}%")
        print(f"Params: omega=[{bp[0]},{bp[1]}], edge={bp[2]}, vol_max={bp[3]}, atr={bp[4]}, cd={bp[5]}, cf={bp[6]}")
        return bp, best
    return None, None

for coin in ['BNB', 'DOGE', 'XRP']:
    search_75(coin)