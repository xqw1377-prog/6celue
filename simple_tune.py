#!/usr/bin/env python3
"""逐项定向调试: 只调1个参数看哪个方向能改善WR"""
from __future__ import annotations
import json, time, copy
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5
from engine.backtest import precompute
from run_24_dc_baseline_gate import BASELINE, check_gates

def check_g2(m, b):
    fails = []
    wr = float(m.get("wr", 0.0)) * 100.0
    if wr + 1e-9 < b["wr"]: fails.append("WR")
    if float(m.get("pf", 0.0)) + 1e-9 < b["pf"]: fails.append("PF")
    if int(m.get("max_cl", 99)) > int(b["cl"]): fails.append("CL")
    if float(m.get("dd_pct", 999.0)) > float(b["dd"]) + 1e-9: fails.append("DD")
    if float(m.get("ann_pct", 0.0)) + 1e-9 < b["ann"]: fails.append("Ann")
    if float(m.get("r_dd", 0.0)) + 1e-9 < b["r_dd"]: fails.append("R/DD")
    return (len(fails) == 0, fails)

def main():
    t0 = time.time()
    results = {}
    COIN_ORDER = ["AVAX", "BCH", "SOL", "BTC", "AAVE", "HYPE", "ENA", "OP", "BNB"]

    for coin in COIN_ORDER:
        print(f"\n>>> {coin}", flush=True)
        b = BASELINE[coin]
        df = run_v5.load_data(coin)
        ind = precompute(df)
        base_cfg = run_v5.load_config(coin)

        m0 = run_v5.run_coin(coin, verbose=False, cfg=base_cfg, precomputed=(df, ind))
        ok0, fails0 = check_g2(m0, b)
        print(f"  baseline: WR={m0['wr']*100:.2f}% PF={m0['pf']:.2f} CL={m0['max_cl']} DD={m0['dd_pct']:.2f}% Ann={m0['ann_pct']:.1f}% ok={ok0}")

        if ok0:
            results[coin] = {"cfg": base_cfg, "metrics": m0}
            continue

        sig = base_cfg["signal"]
        ex = base_cfg["exit_rules"]
        ol0 = float(sig["omega_range"][0])
        oh0 = float(sig["omega_range"][1])

        print(f"  tuning omega_low from {ol0}...", flush=True)
        best = None
        best_score = -1e30

        for ol in [ol0 - 0.15, ol0 - 0.10, ol0 - 0.05, ol0 - 0.02, ol0, ol0 + 0.05]:
            if ol < 0.3:
                continue
            cfg = copy.deepcopy(base_cfg)
            cfg["signal"]["omega_range"][0] = ol
            m = run_v5.run_coin(coin, verbose=False, cfg=cfg, precomputed=(df, ind))
            if not m:
                continue
            ok, fails = check_g2(m, b)
            score = m["ann_pct"] * 10 + m["r_dd"]
            wr = m["wr"] * 100.0
            print(f"    ol={ol:.2f}: WR={wr:.2f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['dd_pct']:.2f}% Ann={m['ann_pct']:.1f}% ok={ok} [{time.time()-t0:.0f}s]")
            if ok and score > best_score:
                best_score = score
                best = {"cfg": cfg, "metrics": m}

        # Try confirm_bars variations
        for cf in [1, 2, 3]:
            if cf == int(ex["confirm_bars"]):
                continue
            cfg = copy.deepcopy(base_cfg)
            cfg["exit_rules"]["confirm_bars"] = cf
            m = run_v5.run_coin(coin, verbose=False, cfg=cfg, precomputed=(df, ind))
            if not m:
                continue
            ok, fails = check_g2(m, b)
            score = m["ann_pct"] * 10 + m["r_dd"]
            wr = m["wr"] * 100.0
            print(f"    cf={cf}: WR={wr:.2f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['dd_pct']:.2f}% Ann={m['ann_pct']:.1f}% ok={ok} [{time.time()-t0:.0f}s]")
            if ok and score > best_score:
                best_score = score
                best = {"cfg": cfg, "metrics": m}

        # Try ATR variations
        for atr in [14, 16, 18, 20]:
            cfg = copy.deepcopy(base_cfg)
            cfg["exit_rules"]["atr_sl_multiplier"] = atr
            m = run_v5.run_coin(coin, verbose=False, cfg=cfg, precomputed=(df, ind))
            if not m:
                continue
            ok, fails = check_g2(m, b)
            score = m["ann_pct"] * 10 + m["r_dd"]
            wr = m["wr"] * 100.0
            print(f"    atr={atr}: WR={wr:.2f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['dd_pct']:.2f}% Ann={m['ann_pct']:.1f}% ok={ok} [{time.time()-t0:.0f}s]")
            if ok and score > best_score:
                best_score = score
                best = {"cfg": cfg, "metrics": m}

        # Try trail variations
        for trail in [0.15, 0.18, 0.20, 0.25]:
            cfg = copy.deepcopy(base_cfg)
            cfg["exit_rules"]["trailing_step"] = trail
            m = run_v5.run_coin(coin, verbose=False, cfg=cfg, precomputed=(df, ind))
            if not m:
                continue
            ok, fails = check_g2(m, b)
            score = m["ann_pct"] * 10 + m["r_dd"]
            wr = m["wr"] * 100.0
            print(f"    trail={trail}: WR={wr:.2f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['dd_pct']:.2f}% Ann={m['ann_pct']:.1f}% ok={ok} [{time.time()-t0:.0f}s]")
            if ok and score > best_score:
                best_score = score
                best = {"cfg": cfg, "metrics": m}

        # Try rr variations
        for rr in [2.0, 2.5, 3.5, 4.0, 5.0]:
            cfg = copy.deepcopy(base_cfg)
            cfg["exit_rules"]["max_rr"] = rr
            m = run_v5.run_coin(coin, verbose=False, cfg=cfg, precomputed=(df, ind))
            if not m:
                continue
            ok, fails = check_g2(m, b)
            score = m["ann_pct"] * 10 + m["r_dd"]
            wr = m["wr"] * 100.0
            print(f"    rr={rr}: WR={wr:.2f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['dd_pct']:.2f}% Ann={m['ann_pct']:.1f}% ok={ok} [{time.time()-t0:.0f}s]")
            if ok and score > best_score:
                best_score = score
                best = {"cfg": cfg, "metrics": m}

        if best:
            m = best["metrics"]
            print(f"  BEST {coin}: WR={m['wr']*100:.2f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['dd_pct']:.2f}% Ann={m['ann_pct']:.1f}% r_dd={m['r_dd']:.1f}")
            results[coin] = best
        else:
            print(f"  NO FEASIBLE for {coin} [{time.time()-t0:.0f}s total]")

    print(f"\n=== DONE: {time.time()-t0:.0f}s, {len(results)}/{len(COIN_ORDER)} passed ===")
    for coin, r in results.items():
        m = r["metrics"]
        print(f"  {coin}: WR={m['wr']*100:.2f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['dd_pct']:.2f}% Ann={m['ann_pct']:.1f}%")

    out = Path("outputs/simple_tune_results.json")
    out.parent.mkdir(exist_ok=True)
    safe = {c: {"cfg": r["cfg"], "metrics": {k: float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v for k, v in r["metrics"].items()}} for c, r in results.items()}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(safe, f, indent=2, ensure_ascii=False)
    print(f"Saved: {out}")

if __name__ == "__main__":
    main()