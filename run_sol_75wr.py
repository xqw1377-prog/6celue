#!/usr/bin/env python3
"""SOL 超75% 专项优化"""
import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics

df = pl.read_parquet("data/sol_futures_3m_4y.parquet")
ind = precompute(df)
years = len(df) / (365.25 * 24 * 20)

best_score = -1e18
best_m = None
best_p = None

ols = [1.0, 1.2, 1.4, 1.6, 1.8, 2.0]
ohs = [3.0, 4.0, 5.0, 6.0, 8.0, 10.0]
edges = [0.003, 0.004, 0.005, 0.006, 0.008]
vols = [0.2, 0.25, 0.3, 0.4, 0.5]
atrs = [18.0, 20.0, 22.0, 25.0, 30.0, 35.0]
trails = [0.15, 0.2, 0.25, 0.3, 0.35, 0.4]
rrs = [2.0, 2.5, 3.0, 4.0, 5.0, 6.0]
cds = [15, 20, 25, 30, 35]
cfs = [2, 3, 4, 5, 6]
mhs = [960, 1440, 1920]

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
                        ol, oh, vm, eg, False, False, 20.0,
                    )
                except Exception:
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
                                        except Exception:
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

                                        if cl > 4 or dd > 10 or pf < 5.0 or nyr < 100:
                                            continue

                                        score = (wr * 100) * min(pf, 12) * max(1, (15-dd)/12) * max(1, (5-cl)/4)
                                        if wr >= 0.75:
                                            score *= 1.5
                                        if wr >= 0.77:
                                            score *= 1.8
                                        if wr >= 0.78:
                                            score *= 2.5
                                        if wr >= 0.79:
                                            score *= 3.0
                                        if cl <= 2:
                                            score *= 1.4
                                        if cl <= 3:
                                            score *= 1.2
                                        if dd <= 5:
                                            score *= 1.3
                                        if dd <= 8:
                                            score *= 1.1

                                        if score > best_score:
                                            best_score = score
                                            best_m = m
                                            best_p = (ol, oh, eg, vm, atr, tr, rr, cd, cf, mh)
                                            print(f"SOL wr={wr*100:.1f}% pf={pf:.2f} cl={cl} dd={dd:.1f}% ann={ann:.1f}% nyr={nyr:.1f} score={score:.1f}")

print("=" * 80)
print(f"BEST: params={best_p}")
print(f"BEST: metrics={best_m}")