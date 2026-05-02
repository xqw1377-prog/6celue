#!/usr/bin/env python3
"""用 run_coin 快速搜索：通过修改 cfg 参数找过门禁的解"""
from __future__ import annotations
import json, time, copy
from pathlib import Path
import sys, random
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5
from engine.backtest import precompute
from run_24_dc_baseline_gate import BASELINE, check_gates

COIN_ORDER = ["AVAX", "BCH", "SOL", "BTC", "AAVE", "HYPE", "ENA", "OP", "BNB"]
TRIALS = 40
SEED = 42

def check_gates2(m, b):
    fails = []
    wr_pct = float(m.get("wr", 0.0)) * 100.0
    if wr_pct + 1e-9 < b["wr"]: fails.append(f"WR {wr_pct:.2f}% < {b['wr']:.2f}%")
    if float(m.get("pf", 0.0)) + 1e-9 < b["pf"]: fails.append(f"PF {m.get('pf'):.2f} < {b['pf']:.2f}")
    if int(m.get("max_cl", 99)) > int(b["cl"]): fails.append(f"CL {m.get('max_cl')} > {b['cl']}")
    if float(m.get("dd_pct", 999.0)) > float(b["dd"]) + 1e-9: fails.append(f"DD% {m.get('dd_pct'):.2f} > {b['dd']:.2f}")
    if float(m.get("ann_pct", 0.0)) + 1e-9 < b["ann"]: fails.append(f"Ann% {m.get('ann_pct'):.1f} < {b['ann']:.1f}")
    if float(m.get("r_dd", 0.0)) + 1e-9 < b["r_dd"]: fails.append(f"R/DD {m.get('r_dd'):.1f} < {b['r_dd']:.1f}")
    return (len(fails) == 0, fails)

def sample_cfg(base_cfg, rng):
    cfg = copy.deepcopy(base_cfg)
    sig = cfg["signal"]
    ex = cfg["exit_rules"]
    b = BASELINE.get(cfg.get("_coin", ""), {})
    b_wr = b.get("wr", 77)
    b_pf = b.get("pf", 8)
    b_cl = b.get("cl", 4)

    ol0 = float(sig["omega_range"][0])
    oh0 = float(sig["omega_range"][1])
    if rng.random() < 0.5:
        ol = rng.choice([ol0 * x for x in [0.88, 0.92, 0.96, 1.0, 1.04, 1.08]])
    else:
        ol = rng.uniform(max(0.5, ol0 * 0.85), min(2.5, ol0 * 1.15))

    if rng.random() < 0.5:
        oh = rng.choice([oh0 * x for x in [0.92, 0.96, 1.0, 1.05, 1.10]])
    else:
        oh = rng.uniform(ol + 0.3, min(15.0, oh0 * 1.15))

    vol0 = float(sig["volume_ratio_max"])
    vol = rng.uniform(max(0.15, vol0 * 0.7), min(1.5, vol0 * 1.3))

    edge0 = float(sig["edge_threshold"])
    edge = rng.uniform(max(0.001, edge0 * 0.7), min(0.015, edge0 * 1.3))

    atr0 = float(ex["atr_sl_multiplier"])
    atr = int(rng.choice([12, 14, 16, 18, 20, 22, 25, 28, 30, 35, atr0]))

    trail0 = float(ex["trailing_step"])
    trail = rng.uniform(max(0.10, trail0 * 0.7), min(0.50, trail0 * 1.3))

    rr0 = float(ex["max_rr"])
    rr = rng.uniform(max(2.0, rr0 * 0.7), min(6.0, rr0 * 1.3))

    cd0 = int(ex["cooldown_bars"])
    cd = int(rng.choice([3, 5, 8, 10, 15, 20, 25, 30, 35, cd0]))

    cf0 = int(ex["confirm_bars"])
    cf = int(rng.choice([1, 2, 3, 4, 5, 6, 7, 8, cf0]))

    sig["omega_range"] = [round(ol, 4), round(oh, 4)]
    sig["volume_ratio_max"] = round(vol, 4)
    sig["edge_threshold"] = round(edge, 5)
    ex["atr_sl_multiplier"] = atr
    ex["trailing_step"] = round(trail, 4)
    ex["max_rr"] = round(rr, 4)
    ex["cooldown_bars"] = cd
    ex["confirm_bars"] = cf
    return cfg

def main():
    random.seed(SEED)
    t0 = time.time()
    results = {}

    for coin in COIN_ORDER:
        print(f"\n>>> {coin}", flush=True)
        b = BASELINE[coin]
        df = run_v5.load_data(coin)
        ind = precompute(df)
        base_cfg = run_v5.load_config(coin)
        base_cfg["_coin"] = coin

        m0 = run_v5.run_coin(coin, verbose=False, precomputed=(df, ind))
        ok0, fails0 = check_gates2(m0, b)
        print(f"  baseline: WR={m0['wr']*100:.2f}% PF={m0['pf']:.2f} CL={m0['max_cl']} DD={m0['dd_pct']:.2f}% Ann={m0['ann_pct']:.1f}% ok={ok0} fails={fails0}")

        if ok0:
            results[coin] = {"cfg": base_cfg, "metrics": m0}
            continue

        best = None
        best_score = -1e30
        for i in range(TRIALS):
            cfg = sample_cfg(base_cfg, random)
            m = run_v5.run_coin(coin, verbose=False, cfg=cfg, precomputed=(df, ind))
            if not m:
                continue
            ok, fails = check_gates2(m, b)
            score = m["ann_pct"] * 10 + m["r_dd"]
            if ok and score > best_score:
                best_score = score
                best = {"cfg": cfg, "metrics": m}
                print(f"  [{i+1}/{TRIALS}] FOUND: WR={m['wr']*100:.2f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['dd_pct']:.2f}% Ann={m['ann_pct']:.1f}% r_dd={m['r_dd']:.1f} | score={score:.1f}")
            if (i + 1) % 10 == 0:
                print(f"  progress {i+1}/{TRIALS} ({time.time()-t0:.0f}s elapsed, best_score={best_score:.1f})")

        if best:
            m = best["metrics"]
            print(f"  BEST for {coin}: WR={m['wr']*100:.2f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['dd_pct']:.2f}% Ann={m['ann_pct']:.1f}% r_dd={m['r_dd']:.1f}")
            results[coin] = best
        else:
            print(f"  No feasible after {TRIALS} trials")

    print(f"\n=== TOTAL: {time.time()-t0:.0f}s | Passed {len(results)}/{len(COIN_ORDER)} ===")
    for coin, r in results.items():
        m = r["metrics"]
        print(f"  {coin}: WR={m['wr']*100:.2f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['dd_pct']:.2f}% Ann={m['ann_pct']:.1f}%")

    out = Path("outputs/fast_runcoin_results.json")
    out.parent.mkdir(exist_ok=True)
    safe = {}
    for coin, r in results.items():
        m = r["metrics"]
        cfg = r["cfg"]
        cfg_clean = {k: v for k, v in cfg.items() if k != "_coin"}
        safe[coin] = {
            "cfg": cfg_clean,
            "metrics": {k: float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v for k, v in m.items()}
        }
    with open(out, "w", encoding="utf-8") as f:
        json.dump(safe, f, indent=2, ensure_ascii=False)
    print(f"Saved: {out}")

if __name__ == "__main__":
    main()