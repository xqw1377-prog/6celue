#!/usr/bin/env python3
"""定向参数扫描: omega_low 范围 + confirm_bars 组合"""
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
    wr_pct = float(m.get("wr", 0.0)) * 100.0
    if wr_pct + 1e-9 < b["wr"]: fails.append(f"WR {wr_pct:.2f}% < {b['wr']:.2f}%")
    if float(m.get("pf", 0.0)) + 1e-9 < b["pf"]: fails.append(f"PF {m.get('pf'):.2f} < {b['pf']:.2f}")
    if int(m.get("max_cl", 99)) > int(b["cl"]): fails.append(f"CL {m.get('max_cl')} > {b['cl']}")
    if float(m.get("dd_pct", 999.0)) > float(b["dd"]) + 1e-9: fails.append(f"DD% {m.get('dd_pct'):.2f} > {b['dd']:.2f}")
    if float(m.get("ann_pct", 0.0)) + 1e-9 < b["ann"]: fails.append(f"Ann% {m.get('ann_pct'):.1f} < {b['ann']:.1f}")
    if float(m.get("r_dd", 0.0)) + 1e-9 < b["r_dd"]: fails.append(f"R/DD {m.get('r_dd'):.1f} < {b['r_dd']:.1f}")
    return (len(fails) == 0, fails)

def run_cfg(coin, cfg, df, ind):
    return run_v5.run_coin(coin, verbose=False, cfg=cfg, precomputed=(df, ind))

COIN_ORDER = ["AVAX", "BCH", "SOL", "BTC", "AAVE", "HYPE", "ENA", "OP", "BNB"]

def main():
    t0 = time.time()
    results = {}

    for coin in COIN_ORDER:
        print(f"\n>>> {coin}", flush=True)
        b = BASELINE[coin]
        df = run_v5.load_data(coin)
        ind = precompute(df)
        base_cfg = run_v5.load_config(coin)

        m0 = run_cfg(coin, base_cfg, df, ind)
        ok0, fails0 = check_g2(m0, b)
        print(f"  baseline: WR={m0['wr']*100:.2f}% PF={m0['pf']:.2f} CL={m0['max_cl']} DD={m0['dd_pct']:.2f}% Ann={m0['ann_pct']:.1f}% ok={ok0} fails={fails0}")

        if ok0:
            results[coin] = {"cfg": base_cfg, "metrics": m0}
            print(f"  PASSES BASELINE - skipping")
            continue

        sig = base_cfg["signal"]
        ex = base_cfg["exit_rules"]
        ol0 = float(sig["omega_range"][0])
        oh0 = float(sig["omega_range"][1])
        vol0 = float(sig["volume_ratio_max"])
        edge0 = float(sig["edge_threshold"])
        atr0 = float(ex["atr_sl_multiplier"])
        trail0 = float(ex["trailing_step"])
        rr0 = float(ex["max_rr"])
        cd0 = int(ex["cooldown_bars"])
        cf0 = int(ex["confirm_bars"])

        best = None
        best_score = -1e30
        n_tested = 0
        n_found = 0

        # 定向扫描: omega_low 从 0.5 到 ol0+0.2, confirm_bars 1-8
        for ol in [0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2]:
            if ol > ol0 + 0.3:
                continue
            for oh in sorted(set([oh0, oh0 * 0.9, oh0 * 1.1, 4.0, 6.0, 8.0, 10.0])):
                if oh <= ol + 0.2:
                    continue
                for cf in [1, 2, 3, 4, 5, 6, 8]:
                    for cd in sorted(set([cd0, 3, 5, 8, 10, 15, 20])):
                        for atr in sorted(set([atr0, 14, 16, 18, 20, 22, 25])):
                            for trail in sorted(set([trail0, 0.15, 0.18, 0.20, 0.22, 0.25])):
                                for rr in sorted(set([rr0, 2.5, 3.0, 3.5, 4.0])):
                                    for vol in sorted(set([vol0, 0.2, 0.3, 0.4, 0.5, 0.6])):
                                        for edge in sorted(set([edge0, 0.003, 0.004, 0.005])):
                                            cfg = copy.deepcopy(base_cfg)
                                            cfg["signal"]["omega_range"] = [ol, oh]
                                            cfg["signal"]["volume_ratio_max"] = vol
                                            cfg["signal"]["edge_threshold"] = edge
                                            cfg["exit_rules"]["atr_sl_multiplier"] = atr
                                            cfg["exit_rules"]["trailing_step"] = trail
                                            cfg["exit_rules"]["max_rr"] = rr
                                            cfg["exit_rules"]["cooldown_bars"] = cd
                                            cfg["exit_rules"]["confirm_bars"] = cf

                                            m = run_cfg(coin, cfg, df, ind)
                                            n_tested += 1
                                            if not m:
                                                continue
                                            ok, fails = check_g2(m, b)
                                            if ok:
                                                n_found += 1
                                                score = m["ann_pct"] * 10 + m["r_dd"]
                                                if score > best_score:
                                                    best_score = score
                                                    best = {"cfg": cfg, "metrics": m}
                                                    print(f"  [{n_tested}] FOUND #{n_found}: ol={ol} oh={oh} cf={cf} cd={cd} atr={atr} trail={trail} rr={rr} vol={vol} edge={edge}")
                                                    print(f"       WR={m['wr']*100:.2f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['dd_pct']:.2f}% Ann={m['ann_pct']:.1f}% r_dd={m['r_dd']:.1f}")
                                            if n_tested % 2000 == 0:
                                                print(f"  {coin}: {n_tested} tested, {n_found} found, best_score={best_score:.1f}, elapsed={time.time()-t0:.0f}s")

        elapsed = time.time() - t0
        if best:
            m = best["metrics"]
            print(f"  BEST {coin}: WR={m['wr']*100:.2f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['dd_pct']:.2f}% Ann={m['ann_pct']:.1f}% r_dd={m['r_dd']:.1f} | {n_tested} trials, {elapsed:.0f}s total")
            results[coin] = best
        else:
            print(f"  NO FEASIBLE for {coin} after {n_tested} trials, {elapsed:.0f}s total")

    print(f"\n=== DONE: {time.time()-t0:.0f}s total, {len(results)}/{len(COIN_ORDER)} coins passed ===")
    for coin, r in results.items():
        m = r["metrics"]
        print(f"  {coin}: WR={m['wr']*100:.2f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['dd_pct']:.2f}% Ann={m['ann_pct']:.1f}%")

    out = Path("outputs/directed_search_results.json")
    out.parent.mkdir(exist_ok=True)
    safe = {c: {"cfg": r["cfg"], "metrics": {k: float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v for k, v in r["metrics"].items()}} for c, r in results.items()}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(safe, f, indent=2, ensure_ascii=False)
    print(f"Saved: {out}")

if __name__ == "__main__":
    main()