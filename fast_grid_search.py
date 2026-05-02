#!/usr/bin/env python3
"""极致快搜: 只搜 omega_low (WR最敏感参数)，其他全锁死"""
from __future__ import annotations
import json, time
from pathlib import Path
import polars as pl
import sys
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from engine.backtest import precompute, gen_signals, bt_v4, calc_metrics

COST = 0.0012

BASELINE = {
    "AVAX": {"wr": 77.66, "pf": 7.59, "cl": 4, "dd": 9.4, "ann": 317.8, "r_dd": 33.7},
    "BCH":  {"wr": 75.38, "pf": 5.46, "cl": 5, "dd": 9.0, "ann": 257.9, "r_dd": 28.6},
    "SOL":  {"wr": 77.31, "pf": 9.61, "cl": 3, "dd": 5.2, "ann": 111.8, "r_dd": 21.6},
    "BTC":  {"wr": 75.71, "pf": 5.18, "cl": 3, "dd": 7.4, "ann": 144.6, "r_dd": 19.6},
    "AAVE": {"wr": 76.53, "pf": 10.68, "cl": 5, "dd": 5.7, "ann": 384.5, "r_dd": 67.3},
    "HYPE": {"wr": 79.30, "pf": 12.46, "cl": 3, "dd": 5.1, "ann": 680.5, "r_dd": 132.2},
    "ENA":  {"wr": 73.99, "pf": 17.32, "cl": 4, "dd": 5.2, "ann": 632.4, "r_dd": 120.3},
    "OP":   {"wr": 79.60, "pf": 5.20, "cl": 4, "dd": 10.0, "ann": 480.0, "r_dd": 48.0},
    "BNB":  {"wr": 75.70, "pf": 6.08, "cl": 4, "dd": 6.7, "ann": 291.9, "r_dd": 43.8},
}

BASE_CFG = {
    "AVAX": {"ol": 1.0, "oh": 12.0, "vol": 0.45, "edge": 0.0045, "atr": 21.0, "trail": 0.22, "rr": 3.0, "cd": 3, "cf": 4, "kf": 0},
    "BCH":  {"ol": 1.4, "oh": 5.0,  "vol": 0.80, "edge": 0.005,  "atr": 18.0, "trail": 0.23, "rr": 3.5, "cd": 40, "cf": 1, "kf": 1},
    "SOL":  {"ol": 1.2, "oh": 3.0,  "vol": 0.20, "edge": 0.003,  "atr": 30.0, "trail": 0.20, "rr": 2.5, "cd": 25, "cf": 3, "kf": 0},
    "BTC":  {"ol": 0.5, "oh": 4.0,  "vol": 1.00, "edge": 0.005,  "atr": 30.0, "trail": 0.25, "rr": 4.0, "cd": 5, "cf": 8, "kf": 1},
    "AAVE": {"ol": 1.0, "oh": 12.0, "vol": 0.45, "edge": 0.004,  "atr": 22.0, "trail": 0.22, "rr": 3.0, "cd": 5, "cf": 4, "kf": 0},
    "HYPE": {"ol": 1.0, "oh": 8.0,  "vol": 0.30, "edge": 0.003,  "atr": 20.0, "trail": 0.22, "rr": 3.0, "cd": 5, "cf": 3, "kf": 0},
    "ENA":  {"ol": 1.0, "oh": 8.0,  "vol": 0.30, "edge": 0.004,  "atr": 18.0, "trail": 0.22, "rr": 3.0, "cd": 5, "cf": 3, "kf": 0},
    "OP":   {"ol": 1.0, "oh": 10.0, "vol": 0.35, "edge": 0.003,  "atr": 20.0, "trail": 0.22, "rr": 3.0, "cd": 5, "cf": 4, "kf": 0},
    "BNB":  {"ol": 1.0, "oh": 10.0, "vol": 0.35, "edge": 0.004,  "atr": 20.0, "trail": 0.22, "rr": 3.0, "cd": 5, "cf": 4, "kf": 0},
}

def check_gates(m: dict, b: dict) -> tuple[bool, list[str]]:
    fails = []
    if float(m.get("wr", 0.0)) * 100.0 + 1e-9 < b["wr"]: fails.append(f"WR")
    if float(m.get("pf", 0.0)) + 1e-9 < b["pf"]: fails.append(f"PF")
    if int(m.get("max_cl", 99)) > int(b["cl"]): fails.append(f"CL")
    if float(m.get("dd_pct", 999.0)) > float(b["dd"]) + 1e-9: fails.append(f"DD")
    if float(m.get("ann_pct", 0.0)) + 1e-9 < b["ann"]: fails.append(f"Ann")
    if float(m.get("r_dd", 0.0)) + 1e-9 < b["r_dd"]: fails.append(f"R/DD")
    return (len(fails) == 0, fails)

def run_trial(ind, years, ol, oh, vol, edge, atr, trail, rr, cd, cf, kf):
    sig_r, sig_s = gen_signals(
        ind["omega"], ind["is_event"], ind["vol_ratio"],
        ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"], ind["c"],
        ind.get("adx"), ind.get("pdi"), ind.get("mdi"),
        ol, oh, vol, edge, bool(kf), False, 25.0,
    )
    prs = bt_v4(ind["h"], ind["lo"], ind["c"], ind["o"], sig_r, sig_s, atr, 60, trail, rr, cd, cf, 2400, COST)
    return calc_metrics(prs, years, 0.05)

def main():
    t0 = time.time()
    results = {}

    for coin in ["AVAX", "BCH", "SOL", "BTC", "AAVE", "HYPE", "ENA", "OP", "BNB"]:
        print(f"\n>>> {coin}", flush=True)
        df = pl.read_parquet(ROOT / "data" / f"{coin.lower()}_futures_3m_4y.parquet")
        ind = precompute(df)
        years = float(df["timestamp"].max() - df["timestamp"].min()) / (365.25 * 24 * 3600 * 1000)
        b = BASELINE[coin]
        base = BASE_CFG[coin]

        # 原始基准
        m0 = run_trial(ind, years, **base)
        ok0, fails0 = check_gates(m0, b)
        print(f"  baseline: WR={m0['wr']*100:.2f}% ok={ok0} fails={fails0}")
        if ok0:
            results[coin] = {"cfg": base, "metrics": m0, "note": "baseline already passes"}
            continue

        # 只搜 omega_low 和 confirm_bars
        best = None
        best_score = -1e30
        count = 0
        for ol in [0.8, 0.9, 1.0, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6]:
            for oh in [base["oh"]]:
                for cf in [1, 2, 3, 4, 5, 6]:
                    for cd in [base["cd"]]:
                        m = run_trial(ind, years, ol, oh, base["vol"], base["edge"], base["atr"], base["trail"], base["rr"], cd, cf, base["kf"])
                        count += 1
                        if not m: continue
                        ok, fails = check_gates(m, b)
                        if ok:
                            score = m["ann_pct"] * 10 + m["r_dd"]
                            if score > best_score:
                                best_score = score
                                cfg = {**base, "ol": ol, "oh": oh, "cf": cf, "cd": cd}
                                best = {"cfg": cfg, "metrics": m}
                        if count % 200 == 0:
                            print(f"    {count} trials, best_score={best_score:.1f}")

        print(f"  tested {count} combos in {time.time()-t0:.0f}s, best_score={best_score:.1f}")
        if best:
            m = best["metrics"]
            print(f"  FOUND: WR={m['wr']*100:.2f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['dd_pct']:.2f}% Ann={m['ann_pct']:.1f}% r_dd={m['r_dd']:.1f}")
            results[coin] = best
        else:
            print(f"  No feasible solution with ol/cf only, trying wider search...")

            # 扩大搜索：omega_low + confirm_bars + cooldown + ATR
            for ol in [0.8, 0.9, 1.0, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6]:
                for oh in [base["oh"]]:
                    for cf in [1, 2, 3, 4, 5, 6]:
                        for cd in [3, 5, 8, 10, 15, 20, base["cd"]]:
                            for atr in [14, 16, 18, 20, 22, 25, 28, base["atr"]]:
                                m = run_trial(ind, years, ol, oh, base["vol"], base["edge"], atr, base["trail"], base["rr"], cd, cf, base["kf"])
                                count += 1
                                if not m: continue
                                ok, fails = check_gates(m, b)
                                if ok:
                                    score = m["ann_pct"] * 10 + m["r_dd"]
                                    if score > best_score:
                                        best_score = score
                                        cfg = {**base, "ol": ol, "oh": oh, "cf": cf, "cd": cd, "atr": atr}
                                        best = {"cfg": cfg, "metrics": m}
                                if count % 2000 == 0:
                                    print(f"    {count} trials, best_score={best_score:.1f}")
            if best:
                m = best["metrics"]
                print(f"  FOUND (wider): WR={m['wr']*100:.2f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['dd_pct']:.2f}% Ann={m['ann_pct']:.1f}% r_dd={m['r_dd']:.1f}")
                results[coin] = best
            else:
                print(f"  Still no feasible solution after {count} trials")

    print(f"\n=== TOTAL TIME: {time.time()-t0:.0f}s ===")
    for coin, r in results.items():
        m = r["metrics"]
        print(f"{coin}: WR={m['wr']*100:.2f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['dd_pct']:.2f}% Ann={m['ann_pct']:.1f}%")
    print(f"Passed: {len(results)}/{len(BASELINE)}")

    out = Path("outputs/fast_grid_results.json")
    out.parent.mkdir(exist_ok=True)
    safe = {c: {"cfg": {k: (float(v) if isinstance(v, float) else v) for k, v in r["cfg"].items()}, "metrics": {k: (float(v) if isinstance(v, (int, float)) else v) for k, v in r["metrics"].items()}} for c, r in results.items()}
    with open(out, "w") as f:
        json.dump(safe, f, indent=2, ensure_ascii=False)
    print(f"Saved: {out}")

if __name__ == "__main__":
    main()