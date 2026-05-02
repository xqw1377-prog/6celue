#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path

import polars as pl

from engine.backtest import bt_v4, calc_metrics, gen_signals, precompute

ROOT = Path(__file__).resolve().parent
FOCUS_COINS = ["LINK", "NEAR", "XMR", "AVAX"]


def load_cfg(coin: str) -> dict:
    path = ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_data(coin: str) -> pl.DataFrame:
    return pl.read_parquet(ROOT / "data" / f"{coin.lower()}_futures_3m_4y.parquet")


def run_one(ind: dict, years: float, sig_cfg: dict, ex_cfg: dict, cost: float) -> dict | None:
    sig_r, sig_s = gen_signals(
        ind["omega"], ind["is_event"], ind["vol_ratio"],
        ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"], ind["c"],
        ind.get("adx"), ind.get("pdi"), ind.get("mdi"),
        sig_cfg["omega_low"], sig_cfg["omega_high"], sig_cfg["vol_max"], sig_cfg["edge"],
        sig_cfg["use_kappa"], sig_cfg["use_adx"], sig_cfg["adx_threshold"],
    )
    prs = bt_v4(
        ind["h"], ind["lo"], ind["c"], ind["o"],
        sig_r, sig_s,
        ex_cfg["atr_sl"], ex_cfg["atr_period"], ex_cfg["trail"], ex_cfg["max_rr"],
        ex_cfg["cooldown"], ex_cfg["confirm"], ex_cfg["max_hold"], cost,
    )
    return calc_metrics(prs, years, ex_cfg["risk_pct"])


def optimize_coin(coin: str, iters: int, wr_tolerance: float) -> dict:
    cfg = load_cfg(coin)
    df = load_data(coin)
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    sig = cfg["signal"]
    ex = cfg["exit_rules"]
    cost = float(cfg["cost_model"]["total_per_side"])

    base_sig = {
        "omega_low": float(sig["omega_range"][0]),
        "omega_high": float(sig["omega_range"][1]),
        "vol_max": float(sig["volume_ratio_max"]),
        "edge": float(sig["edge_threshold"]),
        "use_kappa": bool(sig.get("kappa_direction_filter", False)),
        "use_adx": bool(sig.get("adx_filter", False)),
        "adx_threshold": float(sig.get("adx_threshold", 25.0)),
    }
    base_ex = {
        "atr_sl": float(ex["atr_sl_multiplier"]),
        "atr_period": int(ex["atr_period"]),
        "trail": float(ex["trailing_step"]),
        "max_rr": float(ex["max_rr"]),
        "cooldown": int(ex["cooldown_bars"]),
        "confirm": int(ex["confirm_bars"]),
        "max_hold": int(ex["max_hold_bars"]),
        "risk_pct": float(ex.get("risk_pct", 0.05)),
    }

    base = run_one(ind, years, base_sig, base_ex, cost)
    if not base:
        raise RuntimeError(f"baseline backtest failed for {coin}")

    min_wr = float(base["wr"]) - wr_tolerance
    min_pf = float(base["pf"])
    min_trades = max(200, int(float(base["n_trades"]) * 0.85))

    sig_space = {
        "omega_low": [max(0.8, base_sig["omega_low"] + d) for d in (-0.3, -0.2, -0.1, 0.0, 0.1, 0.2)],
        "omega_high": [max(base_sig["omega_low"] + 0.6, base_sig["omega_high"] + d) for d in (-1.0, -0.5, 0.0, 0.5, 1.0)],
        "vol_max": [min(0.95, max(0.2, base_sig["vol_max"] + d)) for d in (-0.15, -0.1, -0.05, 0.0, 0.05, 0.1)],
        "edge": [max(0.002, base_sig["edge"] * k) for k in (0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.3)],
    }
    ex_space = {
        "atr_sl": [max(8.0, base_ex["atr_sl"] + d) for d in (-5.0, -3.0, -2.0, 0.0, 2.0, 3.0, 5.0)],
        "trail": [max(0.1, base_ex["trail"] + d) for d in (-0.1, -0.05, -0.02, 0.0, 0.02, 0.05, 0.1)],
        "max_rr": [max(2.0, base_ex["max_rr"] + d) for d in (-2.0, -1.0, -0.5, 0.0, 0.5, 1.0, 2.0)],
        "cooldown": [max(5, base_ex["cooldown"] + d) for d in (-10, -5, 0, 5, 10)],
        "confirm": [max(1, base_ex["confirm"] + d) for d in (-1, 0, 1, 2)],
        "max_hold": [max(240, int(base_ex["max_hold"] * k)) for k in (0.5, 0.75, 1.0, 1.25, 1.5)],
    }

    best = {
        "metrics": base,
        "signal": dict(base_sig),
        "exit": dict(base_ex),
        "score": -1e18,
    }

    for _ in range(iters):
        trial_sig = {
            "omega_low": random.choice(sig_space["omega_low"]),
            "omega_high": random.choice(sig_space["omega_high"]),
            "vol_max": random.choice(sig_space["vol_max"]),
            "edge": random.choice(sig_space["edge"]),
            "use_kappa": base_sig["use_kappa"],
            "use_adx": base_sig["use_adx"],
            "adx_threshold": base_sig["adx_threshold"],
        }
        if trial_sig["omega_high"] <= trial_sig["omega_low"] + 0.2:
            continue

        trial_ex = {
            "atr_sl": random.choice(ex_space["atr_sl"]),
            "atr_period": base_ex["atr_period"],
            "trail": random.choice(ex_space["trail"]),
            "max_rr": random.choice(ex_space["max_rr"]),
            "cooldown": random.choice(ex_space["cooldown"]),
            "confirm": random.choice(ex_space["confirm"]),
            "max_hold": random.choice(ex_space["max_hold"]),
            "risk_pct": base_ex["risk_pct"],
        }

        m = run_one(ind, years, trial_sig, trial_ex, cost)
        if not m:
            continue
        if int(m["n_trades"]) < min_trades:
            continue
        if float(m["wr"]) < min_wr:
            continue
        if float(m["pf"]) < min_pf:
            continue
        if int(m["max_cl"]) > int(base["max_cl"]):
            continue
        if float(m["dd_pct"]) > float(base["dd_pct"]):
            continue

        score = (
            (float(m["pf"]) - float(base["pf"])) * 4.0
            + (float(base["dd_pct"]) - float(m["dd_pct"])) * 1.2
            + (int(base["max_cl"]) - int(m["max_cl"])) * 1.5
            + (float(m["ann_pct"]) - float(base["ann_pct"])) * 0.02
        )
        if score <= best["score"]:
            continue

        best = {
            "metrics": m,
            "signal": trial_sig,
            "exit": trial_ex,
            "score": score,
        }

    return {
        "coin": coin,
        "baseline": base,
        "optimized": best["metrics"],
        "optimized_signal": best["signal"],
        "optimized_exit": best["exit"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Optimize coins while preserving baseline metrics.")
    parser.add_argument("--coin", nargs="+", default=FOCUS_COINS)
    parser.add_argument("--iters", type=int, default=2000)
    parser.add_argument("--wr-tolerance", type=float, default=0.0, help="Allowed WR drop in absolute ratio, e.g. 0.002 = 0.2%%.")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    random.seed(args.seed)
    t0 = time.time()
    results = {}

    for coin in [c.upper() for c in args.coin]:
        c0 = time.time()
        r = optimize_coin(coin, args.iters, args.wr_tolerance)
        results[coin] = r
        b = r["baseline"]
        o = r["optimized"]
        print(
            f"[{coin}] "
            f"WR {b['wr']*100:.2f}% -> {o['wr']*100:.2f}%, "
            f"PF {b['pf']:.2f} -> {o['pf']:.2f}, "
            f"CL {b['max_cl']} -> {o['max_cl']}, "
            f"DD {b['dd_pct']:.2f}% -> {o['dd_pct']:.2f}% "
            f"({time.time()-c0:.1f}s)"
        )

    print(f"TOTAL {time.time()-t0:.1f}s")
    print("RESULT_JSON=" + json.dumps(results, ensure_ascii=False))


if __name__ == "__main__":
    main()
