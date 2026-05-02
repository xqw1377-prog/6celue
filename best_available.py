import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics_compound

def best_available(coin):
    print(f"\n{coin}:")
    df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    best = None

    for ol in [1.0, 1.2, 1.4, 1.6]:
        for oh in [5.0, 6.0, 8.0, 999.0]:
            for edge in [0.004, 0.005, 0.006]:
                for vol_max in [0.3, 0.4, 0.5, 0.6]:
                    for atr in [18.0, 20.0, 22.0, 25.0]:
                        for trail in [0.2, 0.25, 0.3]:
                            for max_rr in [4.0, 5.0, 6.0]:
                                for cd in [15, 20, 25]:
                                    for cf in [3, 4, 5]:
                                        try:
                                            sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], ol, oh, vol_max, edge, False, False, 25.0)
                                            if len(sr) < 60: continue
                                            prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, atr, 60, trail, max_rr, cd, cf, 960, 0.0006)
                                            if len(prs) < 60: continue
                                            m = calc_metrics_compound(prs, years, 0.05)
                                            if not m: continue

                                            # Score: prioritize WR, then PF, then lower DD, then lower CL
                                            score = m['wr'] * 100 + m['pf'] * 2 + (15 - m['max_dd_pct']) * 0.5 + (6 - m['max_cl']) * 2
                                            if best is None or score > best[1]:
                                                best = (m, score, (ol, oh, edge, vol_max, atr, trail, max_rr, cd, cf))
                                        except:
                                            pass

    if best:
        m = best[0]
        p = best[2]
        print(f"WR={m['wr']*100:.1f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['max_dd_pct']:.1f}%")
        print(f"omega=[{p[0]},{p[1]}], edge={p[2]}, vol={p[3]}, atr={p[4]}, trail={p[5]}, rr={p[6]}, cd={p[7]}, cf={p[8]}")
        return best
    return None

for coin in ['BNB', 'DOGE', 'XRP']:
    best_available(coin)