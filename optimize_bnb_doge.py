#!/usr/bin/env python3
"""BNB DOGE 高胜率优化"""
import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics

def optimize_coin(coin: str):
    df = pl.read_parquet(f"data/{coin.lower()}_futures_3m_4y.parquet")
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    best_score = -1e18
    best_m = None
    best_p = None

    ols = [1.0, 1.2, 1.4, 1.6]
    ohs = [3.0, 4.0, 5.0, 6.0]
    edges = [0.003, 0.004, 0.005]
    vols = [0.2, 0.25, 0.3]
    atrs = [20.0, 25.0, 30.0]
    trails = [0.2, 0.25, 0.3]
    rrs = [2.5, 3.0, 4.0]
    cds = [20, 25, 30]
    cfs = [2, 3, 4]
    mhs = [1440, 1920]

    for ol in ols:
        for oh in ohs:
            if oh <= ol:
                continue
            for eg in edges:
                for vm in vols:
                    try:
                        sr, ss = gen_signals(
                            ind["omega"], ind["is_event"], ind["vol_ratio"],
                            ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"],
                            ind["c"], ind["adx"], ind["pdi"], ind["mdi"],
                            ol, oh, vm, eg, False, False, 25.0,
                        )
                    except:
                        continue
                    if len(sr) < 60:
                        continue

                    for atr in atrs:
                        for tr in trails:
                            for rr in rrs:
                                for cd in cds:
                                    for cf in cfs:
                                        for mh in mhs:
                                            try:
                                                prs = bt_v4(
                                                    ind["h"], ind["lo"], ind["c"], ind["o"],
                                                    sr, ss, atr, 60, tr, rr, cd, cf, mh, 0.0006,
                                                )
                                            except:
                                                continue
                                            if len(prs) < 60:
                                                continue
                                            m = calc_metrics(prs, years, 0.05)
                                            if not m:
                                                continue
                                            wr = float(m["wr"])
                                            cl = int(m["max_cl"])
                                            dd = float(m["dd_pct"])
                                            pf = float(m["pf"])
                                            ann = float(m["ann_pct"])
                                            nyr = float(m["n_yr"])

                                            if wr < 0.72 or cl > 5 or dd > 12 or nyr < 80:
                                                continue

                                            score = (wr * 100) * min(pf, 12) * (1 + (10-dd)/8) * (1 + (4-cl)/3)
                                            if wr >= 0.74:
                                                score *= 1.5
                                            if wr >= 0.75:
                                                score *= 1.8
                                            if cl <= 3:
                                                score *= 1.4
                                            if dd <= 6:
                                                score *= 1.4

                                            if score > best_score:
                                                best_score = score
                                                best_m = m
                                                best_p = (ol, oh, eg, vm, atr, tr, rr, cd, cf, mh)
                                                print(f"{coin} wr={wr*100:.1f}% pf={pf:.2f} cl={cl} dd={dd:.1f}% ann={ann:.0f}% nyr={nyr:.0f}")

    print("=" * 60)
    print(f"{coin} BEST: params={best_p}")
    print(f"{coin} BEST: {best_m}")
    return best_p, best_m

print("Optimizing BNB...")
optimize_coin("BNB")
print("\nOptimizing DOGE...")
optimize_coin("DOGE")
print("Done!")