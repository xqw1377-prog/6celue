from __future__ import annotations

import argparse
import copy
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.backtest import precompute
from optimize_per_coin_v5_table import BASELINE, apply_params, sample_params, write_strategy_json
from run_v5 import jit_warmup, load_config, load_data, run_coin


def gate_shortfall(m: dict, b: dict) -> dict[str, float]:
    wr_pct = float(m.get("wr", 0.0)) * 100.0
    pf = float(m.get("pf", 0.0))
    cl = int(m.get("max_cl", 99))
    dd = float(m.get("dd_pct", 999.0))
    ann = float(m.get("ann_pct", 0.0))
    rdd = float(m.get("r_dd", 0.0))
    return {
        "wr": max(0.0, float(b["wr"]) - wr_pct),
        "pf": max(0.0, float(b["pf"]) - pf),
        "cl": max(0.0, cl - int(b["cl"])),
        "dd": max(0.0, dd - float(b["dd"])),
        "ann": max(0.0, float(b["ann"]) - ann),
        "rdd": max(0.0, float(b["r_dd"]) - rdd),
    }


def near_pass_score(m: dict, b: dict) -> float:
    s = gate_shortfall(m, b)
    penalty = (
        s["cl"] * 1500.0
        + s["dd"] * 500.0
        + s["wr"] * 280.0
        + s["pf"] * 600.0
        + s["ann"] * 8.0
        + s["rdd"] * 35.0
    )
    bonus = (
        float(m.get("ann_pct", 0.0)) * 0.5
        + float(m.get("r_dd", 0.0)) * 6.0
        + float(m.get("pf", 0.0)) * 40.0
        + float(m.get("wr", 0.0)) * 100.0 * 5.0
        - float(m.get("dd_pct", 0.0)) * 12.0
        - int(m.get("max_cl", 0)) * 10.0
    )
    return bonus - penalty


def mutate_local(base_cfg: dict, rng: random.Random, *, intensity: float) -> dict:
    p = sample_params(base_cfg, rng)
    cfg = apply_params(base_cfg, p)
    sig = cfg["signal"]
    ex = cfg["exit_rules"]

    sig["edge_threshold"] = round(max(0.0015, min(0.012, float(sig["edge_threshold"]) + rng.uniform(-0.0009, 0.0009) * intensity)), 6)
    sig["omega_range"][0] = round(max(0.4, min(4.0, float(sig["omega_range"][0]) + rng.uniform(-0.18, 0.18) * intensity)), 4)
    sig["omega_range"][1] = round(max(sig["omega_range"][0] + 0.2, min(12.0, float(sig["omega_range"][1]) + rng.uniform(-0.45, 0.45) * intensity)), 4)
    sig["volume_ratio_max"] = round(max(0.1, min(1.4, float(sig["volume_ratio_max"]) + rng.uniform(-0.12, 0.12) * intensity)), 4)

    ex["atr_sl_multiplier"] = round(max(8.0, min(45.0, float(ex["atr_sl_multiplier"]) + rng.uniform(-2.5, 2.5) * intensity)), 4)
    ex["trailing_step"] = round(max(0.1, min(0.5, float(ex["trailing_step"]) + rng.uniform(-0.04, 0.04) * intensity)), 4)
    ex["max_rr"] = round(max(2.0, min(8.0, float(ex["max_rr"]) + rng.uniform(-0.7, 0.7) * intensity)), 4)
    ex["cooldown_bars"] = int(max(3, min(60, round(int(ex["cooldown_bars"]) + rng.uniform(-8, 8) * intensity))))
    ex["confirm_bars"] = int(max(1, min(8, round(int(ex["confirm_bars"]) + rng.uniform(-2, 2) * intensity))))
    ex["max_hold_bars"] = int(max(360, min(3200, round(int(ex["max_hold_bars"]) + rng.uniform(-320, 320) * intensity))))
    return cfg


def tune_coin(coin: str, iters: int, seed: int) -> dict:
    b = BASELINE[coin]
    rng = random.Random(seed)
    base_cfg = load_config(coin)
    df = load_data(coin)
    ind = precompute(df)
    cache = (df, ind)

    base_m = run_coin(coin, verbose=False, cfg=base_cfg, precomputed=cache)
    if not base_m:
        raise RuntimeError(f"run_coin failed for {coin}")

    best_cfg = copy.deepcopy(base_cfg)
    best_m = base_m
    best_score = near_pass_score(base_m, b)
    t0 = time.time()

    for i in range(1, iters + 1):
        intensity = 1.0 if i <= iters * 0.6 else 0.55
        trial_cfg = mutate_local(best_cfg if rng.random() < 0.7 else base_cfg, rng, intensity=intensity)
        m = run_coin(coin, verbose=False, cfg=trial_cfg, precomputed=cache)
        if not m:
            continue
        score = near_pass_score(m, b)
        if score > best_score:
            best_score = score
            best_cfg = trial_cfg
            best_m = m
            sf = gate_shortfall(best_m, b)
            print(
                f"[{coin}] improve i={i}/{iters} score={best_score:.2f} shortfall="
                f"wr={sf['wr']:.3f} pf={sf['pf']:.3f} cl={sf['cl']:.0f} dd={sf['dd']:.3f} ann={sf['ann']:.2f} rdd={sf['rdd']:.2f}",
                flush=True,
            )
        if i % 40 == 0:
            sf = gate_shortfall(best_m, b)
            print(
                f"[{coin}] progress {i}/{iters} best_score={best_score:.2f} shortfall="
                f"wr={sf['wr']:.3f} pf={sf['pf']:.3f} cl={sf['cl']:.0f} dd={sf['dd']:.3f} ann={sf['ann']:.2f} rdd={sf['rdd']:.2f}",
                flush=True,
            )

    elapsed = time.time() - t0
    return {
        "coin": coin,
        "baseline": b,
        "base_metrics": base_m,
        "best_metrics": best_m,
        "best_shortfall": gate_shortfall(best_m, b),
        "best_score": best_score,
        "elapsed_sec": round(elapsed, 2),
        "best_config": best_cfg,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--coin", nargs="+", required=True)
    ap.add_argument("--iters", type=int, default=180)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--report", type=str, default="")
    args = ap.parse_args()

    jit_warmup()
    rows = []
    for idx, coin in enumerate([c.upper() for c in args.coin], start=1):
        print(f"\n=== [{idx}/{len(args.coin)}] {coin} ===", flush=True)
        row = tune_coin(coin, args.iters, args.seed + idx)
        rows.append({k: v for k, v in row.items() if k != "best_config"})
        if args.write:
            path = write_strategy_json(coin, row["best_config"])
            print(f"[write] {path}", flush=True)

    if args.report:
        out = Path(args.report)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"[report] {out}", flush=True)


if __name__ == "__main__":
    main()
