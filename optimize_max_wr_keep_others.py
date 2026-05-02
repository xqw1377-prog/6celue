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


def load_cfg(coin: str) -> dict:
    path = ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_data(coin: str) -> pl.DataFrame:
    return pl.read_parquet(ROOT / "data" / f"{coin.lower()}_futures_3m_4y.parquet")


def gen_sig(ind: dict, sig_cfg: dict):
    return gen_signals(
        ind["omega"], ind["is_event"], ind["vol_ratio"],
        ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"], ind["c"],
        ind.get("adx"), ind.get("pdi"), ind.get("mdi"),
        sig_cfg["omega_low"], sig_cfg["omega_high"], sig_cfg["vol_max"], sig_cfg["edge"],
        sig_cfg["use_kappa"], sig_cfg["use_adx"], sig_cfg["adx_threshold"],
    )


def run_metrics(ind: dict, years: float, sig_r, sig_s, ex_cfg: dict, cost: float) -> dict | None:
    prs = bt_v4(
        ind["h"], ind["lo"], ind["c"], ind["o"],
        sig_r, sig_s,
        ex_cfg["atr_sl"], ex_cfg["atr_period"], ex_cfg["trail"], ex_cfg["max_rr"],
        ex_cfg["cooldown"], ex_cfg["confirm"], ex_cfg["max_hold"], cost,
    )
    return calc_metrics(prs, years, ex_cfg["risk_pct"])


def build_space() -> tuple[dict, dict]:
    sig_space = {
        "omega_low": [0.9, 1.0, 1.1, 1.2, 1.4, 1.6, 1.8, 2.0, 2.2, 2.5],
        "omega_high": [3.0, 3.5, 4.0, 5.0, 6.0, 6.5, 7.0, 7.5, 8.0, 9.0, 999.0],
        "vol_max": [0.18, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5, 0.6, 0.7],
        "edge": [0.003, 0.0032, 0.004, 0.0045, 0.00486, 0.0054, 0.006, 0.0066, 0.00702, 0.0078, 0.008, 0.009, 0.01],
        "use_kappa": [False, True],
        "adx": [(False, 25.0), (True, 18.0), (True, 20.0), (True, 25.0)],
    }
    ex_space = {
        "atr_sl": [8.0, 10.0, 12.0, 14.0, 15.0, 16.0, 18.0, 20.0, 22.0, 25.0, 30.0],
        "trail": [0.15, 0.18, 0.2, 0.22, 0.23, 0.24, 0.25, 0.28, 0.3, 0.35],
        "max_rr": [2.0, 2.5, 3.0, 4.0, 4.5, 5.0, 5.5, 6.0, 7.0, 7.5, 8.0],
        "cooldown": [1, 2, 3, 5, 8, 10, 15, 20, 25, 30, 35],
        "confirm": [1, 2, 3, 4, 5, 6],
        "max_hold": [480, 720, 960, 1200, 1440, 1800, 1920, 2160],
    }
    return sig_space, ex_space


def optimize_coin(coin: str, iters: int, seed: int) -> dict:
    random.seed(seed)
    cfg = load_cfg(coin)
    df = load_data(coin)
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    cost = float(cfg["cost_model"]["total_per_side"])

    sig0 = cfg["signal"]
    ex0 = cfg["exit_rules"]
    base_sig = {
        "omega_low": float(sig0["omega_range"][0]),
        "omega_high": float(sig0["omega_range"][1]),
        "vol_max": float(sig0["volume_ratio_max"]),
        "edge": float(sig0["edge_threshold"]),
        "use_kappa": bool(sig0.get("kappa_direction_filter", False)),
        "use_adx": bool(sig0.get("adx_filter", False)),
        "adx_threshold": float(sig0.get("adx_threshold", 25.0)),
    }
    base_ex = {
        "atr_sl": float(ex0["atr_sl_multiplier"]),
        "atr_period": int(ex0["atr_period"]),
        "trail": float(ex0["trailing_step"]),
        "max_rr": float(ex0["max_rr"]),
        "cooldown": int(ex0["cooldown_bars"]),
        "confirm": int(ex0["confirm_bars"]),
        "max_hold": int(ex0["max_hold_bars"]),
        "risk_pct": float(ex0.get("risk_pct", 0.05)),
    }

    sig_r0, sig_s0 = gen_sig(ind, base_sig)
    base = run_metrics(ind, years, sig_r0, sig_s0, base_ex, cost)
    if not base:
        raise RuntimeError(f"baseline backtest failed for {coin}")

    min_pf = float(base["pf"])
    max_dd = float(base["dd_pct"])
    max_dd_r = float(base["max_dd_R"])
    max_cl = int(base["max_cl"])
    min_trades = max(200, int(int(base["n_trades"]) * 0.85))

    sig_space, ex_space = build_space()
    sig_cache: dict = {}
    sig_cache_max = 256

    best = {
        "metrics": base,
        "signal": base_sig,
        "exit": base_ex,
    }

    for _ in range(iters):
        use_adx, adx_thr = random.choice(sig_space["adx"])
        sig_cfg = {
            "omega_low": random.choice(sig_space["omega_low"]),
            "omega_high": random.choice(sig_space["omega_high"]),
            "vol_max": random.choice(sig_space["vol_max"]),
            "edge": random.choice(sig_space["edge"]),
            "use_kappa": random.choice(sig_space["use_kappa"]),
            "use_adx": use_adx,
            "adx_threshold": float(adx_thr),
        }
        if sig_cfg["omega_high"] <= sig_cfg["omega_low"] + 0.2:
            continue

        ex_cfg = {
            "atr_sl": random.choice(ex_space["atr_sl"]),
            "atr_period": base_ex["atr_period"],
            "trail": random.choice(ex_space["trail"]),
            "max_rr": random.choice(ex_space["max_rr"]),
            "cooldown": random.choice(ex_space["cooldown"]),
            "confirm": random.choice(ex_space["confirm"]),
            "max_hold": random.choice(ex_space["max_hold"]),
            "risk_pct": base_ex["risk_pct"],
        }

        sk = (
            float(sig_cfg["omega_low"]),
            float(sig_cfg["omega_high"]),
            float(sig_cfg["vol_max"]),
            float(sig_cfg["edge"]),
            bool(sig_cfg["use_kappa"]),
            bool(sig_cfg["use_adx"]),
            float(sig_cfg["adx_threshold"]),
        )
        sig_pair = sig_cache.get(sk)
        if sig_pair is None:
            try:
                sig_pair = gen_sig(ind, sig_cfg)
            except Exception:
                continue
            if len(sig_cache) >= sig_cache_max:
                sig_cache.pop(next(iter(sig_cache)))
            sig_cache[sk] = sig_pair
        sig_r, sig_s = sig_pair

        m = run_metrics(ind, years, sig_r, sig_s, ex_cfg, cost)
        if not m:
            continue
        if int(m["n_trades"]) < min_trades:
            continue
        if float(m["pf"]) + 1e-12 < min_pf:
            continue
        if float(m["dd_pct"]) - 1e-12 > max_dd:
            continue
        if float(m["max_dd_R"]) - 1e-12 > max_dd_r:
            continue
        if int(m["max_cl"]) > max_cl:
            continue

        if float(m["wr"]) <= float(best["metrics"]["wr"]) + 1e-12:
            continue

        best = {"metrics": m, "signal": sig_cfg, "exit": ex_cfg}

    return {"coin": coin, "baseline": base, "best": best}


def main() -> None:
    p = argparse.ArgumentParser(description="Maximize WR while keeping PF/DD/CL not worse than baseline.")
    p.add_argument("--coin", required=True)
    p.add_argument("--iters", type=int, default=80000)
    p.add_argument("--seed", type=int, default=42)
    args = p.parse_args()

    t0 = time.time()
    r = optimize_coin(args.coin.upper(), args.iters, args.seed)
    b = r["baseline"]
    best = r["best"]["metrics"]
    print(
        f"[{args.coin.upper()}] "
        f"WR {b['wr']*100:.2f}% -> {best['wr']*100:.2f}%, "
        f"PF {b['pf']:.2f} -> {best['pf']:.2f}, "
        f"CL {b['max_cl']} -> {best['max_cl']}, "
        f"DD {b['dd_pct']:.2f}% -> {best['dd_pct']:.2f}% "
        f"(n {b['n_trades']} -> {best['n_trades']})"
    )
    print(f"TOTAL {time.time()-t0:.1f}s")
    print("RESULT_JSON=" + json.dumps(r, ensure_ascii=False))


if __name__ == "__main__":
    main()
