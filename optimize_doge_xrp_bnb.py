import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics_compound

def optimize_coin(coin, target_wr=0.75):
    print(f"\n=== {coin} Optimization ===")
    df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    best_score = -1e18
    best_m = None
    best_p = None

    for ol in [1.0, 1.2, 1.4, 1.6, 1.8]:
        for oh in [4.0, 5.0, 6.0, 8.0, 999.0]:
            if oh <= ol: continue
            for edge in [0.004, 0.005, 0.006, 0.007]:
                for vol_max in [0.3, 0.5, 0.6]:
                    for atr in [18.0, 20.0, 22.0, 25.0]:
                        for trail in [0.2, 0.25, 0.3]:
                            for max_rr in [4.0, 5.0, 6.0]:
                                for cd in [15, 20, 25, 30]:
                                    for cf in [2, 3, 4]:
                                        sr, ss = gen_signals(
                                            ind['omega'], ind['is_event'], ind['vol_ratio'],
                                            ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                                            ind['c'], ind['adx'], ind['pdi'], ind['mdi'],
                                            ol, oh, vol_max, edge, False, False, 25.0
                                        )
                                        if len(sr) < 60: continue
                                        prs = bt_v4(
                                            ind['h'], ind['lo'], ind['c'], ind['o'],
                                            sr, ss, atr, 60, trail, max_rr, cd, cf, 960, 0.0006
                                        )
                                        if len(prs) < 60: continue
                                        m = calc_metrics_compound(prs, years, 0.05)
                                        if not m: continue

                                        wr = m['wr']
                                        pf = m['pf']
                                        cl = m['max_cl']
                                        dd = m['max_dd_pct']

                                        if cl > 5 or dd > 15 or pf < 3: continue

                                        score = wr * 100 * min(pf, 15) * (1 + (15 - dd) / 15) * (1 + (5 - cl) / 5)
                                        if wr >= 0.74: score *= 1.5
                                        if wr >= 0.75: score *= 2.0
                                        if wr >= target_wr: score *= 2.5
                                        if dd <= 10: score *= 1.2
                                        if dd <= 8: score *= 1.3
                                        if cl <= 4: score *= 1.15

                                        if score > best_score:
                                            best_score = score
                                            best_m = m
                                            best_p = (ol, oh, edge, vol_max, atr, trail, max_rr, cd, cf)
                                            print(f"{coin}: WR={wr*100:.1f}% PF={pf:.2f} CL={cl} DD={dd:.1f}% score={score:.1f}")

    if best_m:
        print(f"BEST for {coin}: WR={best_m['wr']*100:.1f}% PF={best_m['pf']:.2f} CL={best_m['max_cl']} DD={best_m['max_dd_pct']:.1f}%")
        print(f"  Params: omega=[{best_p[0]},{best_p[1]}], edge={best_p[2]}, vol_max={best_p[3]}, atr={best_p[4]}, trail={best_p[5]}, max_rr={best_p[6]}, cd={best_p[7]}, cf={best_p[8]}")
        return best_p, best_m
    else:
        print(f"{coin}: No valid params found")
        return None, None

# Run optimization
results = {}
for coin in ['DOGE', 'XRP', 'BNB']:
    p, m = optimize_coin(coin)
    results[coin] = (p, m)