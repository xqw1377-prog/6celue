import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics_compound

def search_all(coin):
    print(f"\n=== {coin} ALL METRICS ===")
    df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    best = None
    bp = None

    # Target: WR>=74%, PF>=5, CL<=4, DD<=10%
    for ol in [1.0, 1.2, 1.4, 1.6, 1.8]:
        for oh in [5.0, 6.0, 8.0, 999.0]:
            if oh <= ol: continue
            for edge in [0.004, 0.005, 0.006]:
                for vol_max in [0.3, 0.4, 0.5, 0.6]:
                    for atr in [18.0, 20.0, 22.0, 25.0]:
                        for trail in [0.2, 0.25, 0.3]:
                            for max_rr in [4.0, 5.0, 6.0]:
                                for cd in [15, 20, 25, 30]:
                                    for cf in [3, 4, 5]:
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

                                        # Strict filters: WR>=74%, PF>=5, CL<=4, DD<=10%
                                        if wr >= 0.74 and pf >= 5.0 and cl <= 4 and dd <= 10.0:
                                            score = wr * 100 + pf * 10 + (10 - dd) * 5 + (5 - cl) * 10
                                            print(f"WR={wr*100:.1f}% PF={pf:.2f} CL={cl} DD={dd:.1f}% omega=[{ol},{oh}]")
                                            if best is None or score > (best['wr']*100 + best['pf']*10 + (10-best['max_dd_pct'])*5 + (5-best['max_cl'])*10):
                                                best = m
                                                bp = (ol, oh, edge, vol_max, atr, trail, max_rr, cd, cf)

    if best:
        print(f"\nBEST: WR={best['wr']*100:.1f}% PF={best['pf']:.2f} CL={best['max_cl']} DD={best['max_dd_pct']:.1f}%")
        print(f"Params: {bp}")
    else:
        print("No config meets all criteria (WR>=74%, PF>=5, CL<=4, DD<=10%)")
        # Relax and show best anyway
        for ol in [1.0, 1.2, 1.4]:
            for oh in [6.0, 8.0, 999.0]:
                for edge in [0.004, 0.005]:
                    for vol_max in [0.5, 0.6]:
                        for atr in [18.0, 20.0]:
                            for cd in [20, 25]:
                                for cf in [3, 4]:
                                    sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], ol, oh, vol_max, edge, False, False, 25.0)
                                    if len(sr) < 60: continue
                                    prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, atr, 60, 0.2, 6.0, cd, cf, 960, 0.0006)
                                    if len(prs) < 60: continue
                                    m = calc_metrics_compound(prs, years, 0.05)
                                    if not m: continue
                                    if m['wr'] >= 0.74 and m['max_cl'] <= 5:
                                        if best is None or m['wr'] > best['wr']:
                                            best = m
                                            bp = (ol, oh, edge, vol_max, atr, 0.2, 6.0, cd, cf)
        if best:
            print(f"FALLBACK BEST: WR={best['wr']*100:.1f}% PF={best['pf']:.2f} CL={best['max_cl']} DD={best['max_dd_pct']:.1f}%")
            print(f"Params: {bp}")

for coin in ['BNB', 'DOGE', 'XRP']:
    search_all(coin)