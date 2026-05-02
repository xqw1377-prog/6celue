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
        "omega_low": [0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.4, 1.6, 1.8, 2.0, 2.2, 2.5, 3.0],
        "omega_high": [2.5, 3.0, 3.5, 4.0, 5.0, 6.0, 6.5, 7.0, 7.5, 8.0, 8.5, 9.0, 12.0, 999.0],
        "vol_max": [0.15, 0.18, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6, 0.7, 0.8],
        "edge": [0.002, 0.0025, 0.003, 0.0032, 0.0035, 0.004, 0.00416, 0.0045, 0.00486, 0.005, 0.0054, 0.006, 0.0066, 0.00702, 0.0078, 0.008, 0.009, 0.01],
        "use_kappa": [False, True],
        "adx": [(False, 25.0), (True, 18.0), (True, 20.0), (True, 25.0)],
    }
    ex_space = {
        "atr_sl": [10.0, 12.0, 14.0, 15.0, 16.0, 18.0, 19.0, 20.0, 21.0, 22.0, 23.0, 25.0, 28.0, 30.0, 35.0, 40.0, 45.0],
        "trail": [0.12, 0.15, 0.16, 0.18, 0.2, 0.22, 0.23, 0.24, 0.25, 0.28, 0.3, 0.35],
        "max_rr": [1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 5.5, 6.0, 7.0, 7.5, 8.0, 10.0],
        "cooldown": [3, 5, 8, 10, 15, 20, 25, 30, 35, 40, 50, 60],
        "confirm": [1, 2, 3, 4, 5, 6, 7, 8],
        "max_hold": [480, 720, 960, 1200, 1440, 1800, 1920, 2160, 2400, 2880, 3600],
        "risk_pct": [0.03, 0.04, 0.05, 0.06],
    }
    return sig_space, ex_space


def score(m: dict, base: dict, need_ann: bool, need_dd: bool) -> float:
    s = 0.0
    if need_ann:
        s += (float(m["ann_pct"]) - float(base["ann_pct"])) * 2.0
    else:
        s += (float(m["ann_pct"]) - float(base["ann_pct"])) * 0.5

    s += (float(m["pf"]) - float(base["pf"])) * 2.0
    s += (float(base["dd_pct"]) - float(m["dd_pct"])) * 30.0
    s += (int(base["max_cl"]) - int(m["max_cl"])) * 5.0
    s += (float(m["wr"]) - float(base["wr"])) * 200.0
    return s


def optimize_coin(
    coin: str,
    iters: int,
    seed: int,
    need_ann: bool,
    need_dd: bool,
    wr_drop: float,
    pf_drop: float,
    dd_rise: float,
    cl_rise: int,
    min_trade_frac: float,
) -> dict:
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

    min_wr = float(base["wr"]) * (1.0 - float(wr_drop))
    min_pf = float(base["pf"]) * (1.0 - float(pf_drop))
    max_dd = float(base["dd_pct"]) + float(dd_rise)
    max_cl = int(base["max_cl"]) + int(cl_rise)
    min_trades = max(200, int(int(base["n_trades"]) * float(min_trade_frac)))

    sig_space, ex_space = build_space()
    sig_cache: dict = {}
    sig_cache_max = 256

    best = None
    best_score = -1e18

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
            "risk_pct": random.choice(ex_space["risk_pct"]),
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
        if float(m["wr"]) + 1e-12 < min_wr:
            continue
        if float(m["pf"]) + 1e-12 < min_pf:
            continue
        if float(m["dd_pct"]) - 1e-12 > max_dd:
            continue
        if int(m["max_cl"]) > max_cl:
            continue

        if need_ann and not (float(m["ann_pct"]) > float(base["ann_pct"]) + 1e-9):
            continue
        if need_dd and not (float(m["dd_pct"]) < float(base["dd_pct"]) - 1e-9):
            continue

        sc = score(m, base, need_ann, need_dd)
        if sc <= best_score:
            continue
        best_score = sc
        best = {"metrics": m, "signal": sig_cfg, "exit": ex_cfg, "score": sc}

    return {"coin": coin, "baseline": base, "best": best}


def main() -> None:
    p = argparse.ArgumentParser(description="Optimize red metrics (ann/DD) while keeping other metrics not worse.")
    p.add_argument("--coin", required=True)
    p.add_argument("--iters", type=int, default=12000)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--need-ann", action="store_true")
    p.add_argument("--need-dd", action="store_true")
    p.add_argument("--wr-drop", type=float, default=0.0)
    p.add_argument("--pf-drop", type=float, default=0.0)
    p.add_argument("--dd-rise", type=float, default=0.0)
    p.add_argument("--cl-rise", type=int, default=0)
    p.add_argument("--min-trade-frac", type=float, default=0.85)
    args = p.parse_args()

    t0 = time.time()
    r = optimize_coin(
        args.coin.upper(),
        args.iters,
        args.seed,
        args.need_ann,
        args.need_dd,
        args.wr_drop,
        args.pf_drop,
        args.dd_rise,
        args.cl_rise,
        args.min_trade_frac,
    )
    b = r["baseline"]
    best = r["best"]["metrics"] if r["best"] else None
    if best:
        print(
            f"[{args.coin.upper()}] "
            f"WR {b['wr']*100:.2f}% -> {best['wr']*100:.2f}%, "
            f"PF {b['pf']:.2f} -> {best['pf']:.2f}, "
            f"CL {b['max_cl']} -> {best['max_cl']}, "
            f"DD {b['dd_pct']:.2f}% -> {best['dd_pct']:.2f}%, "
            f"ANN {b['ann_pct']:.1f} -> {best['ann_pct']:.1f}, "
            f"RDD {b['r_dd']:.1f} -> {best['r_dd']:.1f}"
        )
    else:
        print(f"[{args.coin.upper()}] NOT_FOUND")

    print(f"TOTAL {time.time()-t0:.1f}s")
    print("RESULT_JSON=" + json.dumps(r, ensure_ascii=False))


if __name__ == "__main__":
    main()
