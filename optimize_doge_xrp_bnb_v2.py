import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics_compound

def search_75wr(coin):
    print(f"\n=== {coin} 75% WR Search ===")
    df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    best_m = None
    best_p = None

    # Wider omega range, focus on high WR
    for ol in [1.0, 1.2, 1.4]:
        for oh in [6.0, 8.0, 999.0]:
            for edge in [0.005, 0.006]:
                for vol_max in [0.5, 0.6]:
                    for atr in [18.0, 20.0]:
                        for trail in [0.2]:
                            for max_rr in [5.0, 6.0]:
                                for cd in [20, 25, 30]:
                                    for cf in [3, 4]:
                                        sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], ol, oh, vol_max, edge, False, False, 25.0)
                                        if len(sr) < 60: continue
                                        prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, atr, 60, trail, max_rr, cd, cf, 960, 0.0006)
                                        if len(prs) < 60: continue
                                        m = calc_metrics_compound(prs, years, 0.05)
                                        if not m: continue
                                        wr, pf, cl, dd = m['wr'], m['pf'], m['max_cl'], m['max_dd_pct']
                                        if cl > 5 or dd > 18 or pf < 3: continue
                                        if wr >= 0.74:
                                            print(f"WR={wr*100:.1f}% PF={pf:.2f} CL={cl} DD={dd:.1f}% omega=[{ol},{oh}]")
                                        if best_m is None or (wr > best_m['wr'] and cl <= 5 and dd < 18):
                                            best_m = m
                                            best_p = (ol, oh, edge, vol_max, atr, trail, max_rr, cd, cf)

    if best_m:
        print(f"BEST: WR={best_m['wr']*100:.1f}% PF={best_m['pf']:.2f} CL={best_m['max_cl']} DD={best_m['max_dd_pct']:.1f}%")
    return best_p, best_m

for coin in ['BNB', 'DOGE', 'XRP']:
    search_75wr(coin)