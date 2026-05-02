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


def gen_sig(ind: dict, sig_cfg: dict) -> tuple:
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
        "omega_low": [0.9, 1.0, 1.1, 1.2, 1.4, 1.5, 1.6, 1.8, 2.0],
        "omega_high": [3.0, 3.5, 4.0, 5.0, 6.0, 6.5, 7.0, 7.5, 8.0, 8.5, 9.0],
        "vol_max": [0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6, 0.7],
        "edge": [0.003, 0.0032, 0.004, 0.00416, 0.0045, 0.00486, 0.005, 0.0054, 0.006, 0.0066, 0.00702, 0.0078],
        "use_kappa": [False, True],
        "adx": [(False, 25.0), (True, 18.0), (True, 20.0), (True, 25.0)],
    }
    ex_space = {
        "atr_sl": [15.0, 16.0, 18.0, 19.0, 20.0, 21.0, 22.0, 23.0, 25.0, 30.0],
        "trail": [0.18, 0.2, 0.22, 0.23, 0.24, 0.25, 0.3, 0.35],
        "max_rr": [2.0, 3.0, 4.0, 4.5, 5.0, 5.5, 6.0, 7.0, 7.5, 8.0],
        "cooldown": [5, 10, 15, 20, 25, 30, 35],
        "confirm": [1, 2, 3, 4, 5, 6],
        "max_hold": [960, 1200, 1440, 1800, 1920, 2160],
    }
    return sig_space, ex_space


def meets(m: dict, wr: float, pf: float, cl: int, dd: float) -> bool:
    return (
        float(m["wr"]) >= wr
        and float(m["pf"]) >= pf
        and int(m["max_cl"]) <= cl
        and float(m["dd_pct"]) <= dd
    )


def score(m: dict, wr: float, pf: float, cl: int, dd: float) -> float:
    return (
        (float(m["wr"]) - wr) * 100.0 * 3.0
        + (float(m["pf"]) - pf) * 2.0
        + (dd - float(m["dd_pct"])) * 1.2
        + (cl - int(m["max_cl"])) * 1.0
        + float(m["r_dd"]) * 0.05
    )


def search_coin(coin: str, iters: int, min_trades: int, wr: float, pf: float, cl: int, dd: float, stop_first: bool) -> dict:
    cfg = load_cfg(coin)
    df = load_data(coin)
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    cost = float(cfg["cost_model"]["total_per_side"])
    risk_pct = float((cfg.get("exit_rules") or {}).get("risk_pct", 0.05))

    sig_space, ex_space = build_space()
    best = None
    best_score = -1e18
    sig_cache: dict = {}
    sig_cache_max = 256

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
            "atr_period": 60,
            "trail": random.choice(ex_space["trail"]),
            "max_rr": random.choice(ex_space["max_rr"]),
            "cooldown": random.choice(ex_space["cooldown"]),
            "confirm": random.choice(ex_space["confirm"]),
            "max_hold": random.choice(ex_space["max_hold"]),
            "risk_pct": risk_pct,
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
        if not meets(m, wr, pf, cl, dd):
            continue

        s = score(m, wr, pf, cl, dd)
        if s <= best_score:
            continue
        best_score = s
        best = {"metrics": m, "signal": sig_cfg, "exit": ex_cfg, "score": s}
        if stop_first:
            break

    return {"coin": coin, "best": best}


def main() -> None:
    p = argparse.ArgumentParser(description="Search params to reach target level (WR/PF/CL/DD).")
    p.add_argument("--coin", nargs="+", required=True)
    p.add_argument("--iters", type=int, default=40000)
    p.add_argument("--min-trades", type=int, default=800)
    p.add_argument("--wr", type=float, default=0.77)
    p.add_argument("--pf", type=float, default=7.0)
    p.add_argument("--cl", type=int, default=4)
    p.add_argument("--dd", type=float, default=7.0)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--stop-first", action="store_true")
    args = p.parse_args()

    random.seed(args.seed)
    t0 = time.time()
    results = {}
    for coin in [c.upper() for c in args.coin]:
        c0 = time.time()
        r = search_coin(coin, args.iters, args.min_trades, args.wr, args.pf, args.cl, args.dd, args.stop_first)
        results[coin] = r
        best = r["best"]["metrics"] if r["best"] else None
        if best:
            print(
                f"[{coin}] OK "
                f"WR={best['wr']*100:.2f}% PF={best['pf']:.2f} CL={best['max_cl']} DD={best['dd_pct']:.2f}% "
                f"n={best['n_trades']} ({time.time()-c0:.1f}s)"
            )
        else:
            print(f"[{coin}] NOT_FOUND ({time.time()-c0:.1f}s)")

    print(f"TOTAL {time.time()-t0:.1f}s")
    print("RESULT_JSON=" + json.dumps(results, ensure_ascii=False))


if __name__ == "__main__":
    main()
