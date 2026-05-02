#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import polars as pl

from engine.backtest import bt_v4, calc_metrics, gen_signals, precompute

ROOT = Path(__file__).resolve().parent
DEFAULT_COINS = ["ETH", "SOL"]


def load_data(coin: str) -> pl.DataFrame:
    path = ROOT / "data" / f"{coin.lower()}_futures_3m_4y.parquet"
    if not path.exists():
        raise FileNotFoundError(f"data file not found: {path}")
    return pl.read_parquet(path)


def load_config(coin: str) -> dict:
    path = ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"
    if not path.exists():
        raise FileNotFoundError(f"config file not found: {path}")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def build_search_space() -> dict:
    return {
        "omega_low": [1.0, 1.2, 1.4, 1.6, 1.8],
        "omega_high": [3.0, 4.0, 5.0, 6.0, 8.0],
        "edge": [0.003, 0.004, 0.005, 0.006, 0.008],
        "vol_max": [0.2, 0.25, 0.3, 0.4],
        "use_kappa": [False, True],
        "adx": [(False, 20.0), (True, 25.0)],
        "atr_sl": [18.0, 20.0, 22.0, 25.0, 30.0],
        "trail": [0.15, 0.2, 0.25, 0.3],
        "max_rr": [2.0, 2.5, 3.0, 4.0, 5.0],
        "cooldown": [15, 20, 25, 30, 35],
        "confirm": [2, 3, 4, 5, 6],
        "max_hold": [960, 1440, 1920],
    }


def score_candidate_75w(m: dict, target_wr: float = 0.75) -> float:
    wr = float(m["wr"])
    pf = float(m["pf"])
    cl = int(m["max_cl"])
    dd = float(m["dd_pct"])
    ann = float(m["ann_pct"])
    n_yr = float(m["n_yr"])

    if cl > 5 or dd > 18 or pf < 2.0 or n_yr < 100:
        return -1e18

    base_score = wr * 100.0

    pf_mult = min(pf, 15.0) / 5.0
    dd_mult = (18.0 - dd) / 10.0 + 1.0
    cl_mult = (5 - cl) / 4.0 + 1.0
    ann_mult = min(ann, 600.0) / 300.0 + 0.5

    score = base_score * pf_mult * dd_mult * cl_mult * ann_mult

    if wr >= 0.74:
        score *= 1.3
    if wr >= 0.75:
        score *= 1.5
    if wr >= 0.76:
        score *= 1.2
    if wr >= target_wr:
        score *= 2.0

    if cl <= 3:
        score *= 1.15
    if cl <= 4:
        score *= 1.08
    if dd <= 8:
        score *= 1.1
    if dd <= 12:
        score *= 1.05

    if n_yr > 600:
        score *= 0.9
    if n_yr > 800:
        score *= 0.85

    return score


def score_candidate_stable(m: dict) -> float:
    wr = float(m["wr"])
    pf = float(m["pf"])
    cl = int(m["max_cl"])
    dd = float(m["dd_pct"])
    ann = float(m["ann_pct"])
    n_yr = float(m["n_yr"])

    if cl > 4 or dd > 15 or pf < 3.0 or n_yr < 150 or n_yr > 600:
        return -1e18

    score = wr * 100.0 * pf * (1.0 + (15 - dd) / 15) * (1.0 + (5 - cl) / 5)

    if wr >= 0.75:
        score *= 3.0
    elif wr >= 0.74:
        score *= 2.0
    elif wr >= 0.73:
        score *= 1.5
    elif wr >= 0.72:
        score *= 1.2

    if pf >= 8.0:
        score *= 1.3
    if pf >= 10.0:
        score *= 1.2
    if dd <= 8:
        score *= 1.2
    if cl <= 3:
        score *= 1.15

    return score


def optimize_coin(coin: str, mode: str = "75wr") -> dict:
    t0 = time.time()
    df = load_data(coin)
    cfg = load_config(coin)
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    space = build_search_space()

    target_wr = 0.75 if mode == "75wr" else 0.74

    best_score = -1e18
    best_metrics = None
    best_params = None

    total_combos = (
        len(space["omega_low"]) * len(space["omega_high"]) *
        len(space["edge"]) * len(space["vol_max"]) *
        len(space["use_kappa"]) * len(space["adx"]) *
        len(space["atr_sl"]) * len(space["trail"]) *
        len(space["max_rr"]) * len(space["cooldown"]) *
        len(space["confirm"]) * len(space["max_hold"])
    )
    print(f"[{coin}] Search space: {total_combos:,} combinations, mode={mode}")

    for omega_low in space["omega_low"]:
        for omega_high in space["omega_high"]:
            if omega_high <= omega_low:
                continue
            for edge in space["edge"]:
                for vol_max in space["vol_max"]:
                    for use_kappa in space["use_kappa"]:
                        for use_adx, adx_threshold in space["adx"]:
                            try:
                                sig_r, sig_s = gen_signals(
                                    ind["omega"], ind["is_event"], ind["vol_ratio"],
                                    ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"],
                                    ind["c"], ind["adx"], ind["pdi"], ind["mdi"],
                                    omega_low, omega_high, vol_max, edge, use_kappa, use_adx, adx_threshold,
                                )
                            except Exception:
                                continue
                            if len(sig_r) < 60:
                                continue

                            for atr_sl in space["atr_sl"]:
                                for trail in space["trail"]:
                                    for max_rr in space["max_rr"]:
                                        for cooldown in space["cooldown"]:
                                            for confirm in space["confirm"]:
                                                for max_hold in space["max_hold"]:
                                                    try:
                                                        prs = bt_v4(
                                                            ind["h"], ind["lo"], ind["c"], ind["o"],
                                                            sig_r, sig_s,
                                                            atr_sl, 60, trail, max_rr,
                                                            cooldown, confirm, max_hold, 0.0006,
                                                        )
                                                    except Exception:
                                                        continue
                                                    if len(prs) < 60:
                                                        continue
                                                    m = calc_metrics(prs, years, 0.05)
                                                    if not m:
                                                        continue

                                                    if mode == "stable":
                                                        s = score_candidate_stable(m)
                                                    else:
                                                        s = score_candidate_75w(m, target_wr)

                                                    if s <= best_score:
                                                        continue
                                                    best_score = s
                                                    best_metrics = m
                                                    best_params = {
                                                        "signal": {
                                                            "omega_range": [omega_low, omega_high],
                                                            "edge_threshold": edge,
                                                            "volume_ratio_max": vol_max,
                                                            "kappa_direction_filter": use_kappa,
                                                            "adx_filter": use_adx,
                                                            "adx_threshold": adx_threshold,
                                                        },
                                                        "exit_rules": {
                                                            "atr_sl_multiplier": atr_sl,
                                                            "atr_period": 60,
                                                            "trailing_step": trail,
                                                            "max_rr": max_rr,
                                                            "cooldown_bars": cooldown,
                                                            "confirm_bars": confirm,
                                                            "max_hold_bars": max_hold,
                                                            "risk_pct": 0.05,
                                                        },
                                                    }
                                                    print(json.dumps({
                                                        "coin": coin,
                                                        "mode": mode,
                                                        "wr": m["wr"],
                                                        "pf": m["pf"],
                                                        "max_cl": m["max_cl"],
                                                        "dd_pct": m["dd_pct"],
                                                        "ann_pct": m["ann_pct"],
                                                        "n_yr": m["n_yr"],
                                                        "score": s,
                                                    }, ensure_ascii=False))

    elapsed = time.time() - t0
    print(f"[{coin}] Done in {elapsed:.1f}s, best_score={best_score:.2f}")

    result = {
        "coin": coin,
        "mode": mode,
        "elapsed_s": round(elapsed, 1),
        "best_score": best_score,
        "metrics": best_metrics,
        "params": best_params,
    }

    if best_metrics and best_params:
        out_cfg = dict(cfg)
        out_cfg["signal"] = best_params["signal"]
        out_cfg["exit_rules"] = best_params["exit_rules"]
        result["config"] = out_cfg
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--coin", nargs="+", default=DEFAULT_COINS)
    parser.add_argument("--mode", choices=["75wr", "stable"], default="75wr")
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()

    coins = [c.upper() for c in args.coin]
    results = {}
    for coin in coins:
        r = optimize_coin(coin, mode=args.mode)
        results[coin] = r
        if args.write and r.get("config"):
            path = ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"
            with open(path, "w", encoding="utf-8") as f:
                json.dump(r["config"], f, ensure_ascii=False, indent=2)
            print(f"[{coin}] Written to {path}")

    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()