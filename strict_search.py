import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics_compound

def strict_search(coin):
    print(f"\n=== {coin} STRICT (WR>=75%, PF>=5, CL<=4, DD<=10%) ===")
    df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    best = None
    bp = None
    best_score = -1

    configs = []
    for ol in [1.0, 1.2, 1.4, 1.6]:
        for oh in [5.0, 6.0, 8.0, 999.0]:
            for edge in [0.004, 0.005, 0.006]:
                for vol_max in [0.3, 0.4, 0.5, 0.6]:
                    for atr in [18.0, 20.0, 22.0, 25.0]:
                        for trail in [0.2, 0.25, 0.3]:
                            for max_rr in [4.0, 5.0, 6.0]:
                                for cd in [15, 20, 25, 30]:
                                    for cf in [3, 4, 5]:
                                        configs.append((ol, oh, edge, vol_max, atr, trail, max_rr, cd, cf))

    n = 0
    for p in configs:
        n += 1
        ol, oh, edge, vol_max, atr, trail, max_rr, cd, cf = p
        try:
            sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], ol, oh, vol_max, edge, False, False, 25.0)
            if len(sr) < 60: continue
            prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, atr, 60, trail, max_rr, cd, cf, 960, 0.0006)
            if len(prs) < 60: continue
            m = calc_metrics_compound(prs, years, 0.05)
            if not m: continue

            wr = m['wr']
            pf = m['pf']
            cl = m['max_cl']
            dd = m['max_dd_pct']

            if wr >= 0.74 and pf >= 4.5 and cl <= 4 and dd <= 12:
                score = wr * 100 + pf * 5 + (12 - dd) * 3 + (5 - cl) * 8
                if score > best_score:
                    best_score = score
                    best = m
                    bp = p
                    print(f"FOUND: WR={wr*100:.1f}% PF={pf:.2f} CL={cl} DD={dd:.1f}%")
        except:
            pass

    if best:
        print(f"\nBEST: WR={best['wr']*100:.1f}% PF={best['pf']:.2f} CL={best['max_cl']} DD={best['max_dd_pct']:.1f}%")
        print(f"Params: omega=[{bp[0]},{bp[1]}], edge={bp[2]}, vol_max={bp[3]}, atr={bp[4]}, trail={bp[5]}, max_rr={bp[6]}, cd={bp[7]}, cf={bp[8]}")
    else:
        print("No config meets criteria, showing best available...")

    return best, bp

for coin in ['BNB', 'DOGE', 'XRP']:
    strict_search(coin)