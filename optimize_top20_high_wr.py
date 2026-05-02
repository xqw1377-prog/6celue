#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import polars as pl

from engine.backtest import bt_v4, calc_metrics, gen_signals, precompute

ROOT = Path(__file__).resolve().parent
DEFAULT_COINS = [
    "FET", "SOL", "ENJ", "OP", "DASH", "XMR", "ADA", "ATOM", "SUI", "NEAR",
    "WLD", "ETH", "ETC", "XLM", "BCH", "XRP", "DOGE", "BNB", "AVAX", "ZEC",
]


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
        "omega_low": [1.2, 1.4, 1.6, 1.8, 2.0],
        "omega_high": [3.0, 4.0, 5.0, 6.0, 8.0],
        "edge": [0.003, 0.004, 0.005, 0.006, 0.008],
        "vol_max": [0.2, 0.25, 0.3, 0.4, 0.5, 0.6],
        "use_kappa": [False, True],
        "adx": [(False, 20.0), (True, 18.0), (True, 20.0), (True, 25.0)],
        "atr_sl": [15.0, 18.0, 20.0, 22.0, 25.0, 30.0],
        "trail": [0.2, 0.25, 0.3, 0.35, 0.4, 0.5],
        "max_rr": [2.0, 2.5, 3.0, 4.0, 5.0, 6.0],
        "cooldown": [10, 15, 20, 25, 30],
        "confirm": [1, 2, 3, 4],
        "max_hold": [960, 1440, 1920],
    }


def score_candidate(m: dict) -> float:
    wr = float(m["wr"])
    pf = float(m["pf"])
    cl = int(m["max_cl"])
    dd = float(m["dd_pct"])
    ann = float(m["ann_pct"])
    n_yr = float(m["n_yr"])

    if cl > 5 or dd > 20 or pf < 2.5 or n_yr < 120:
        return -1e18

    score = (wr * 100.0) * min(pf, 12.0) * (1.0 + (20.0 - dd) / 20.0) * (1.0 + (6 - cl) / 6.0) * (1.0 + min(ann, 900.0) / 900.0)
    if wr >= 0.70:
        score *= 1.5
    if wr >= 0.72:
        score *= 1.1
    if cl <= 4:
        score *= 1.08
    return score


def optimize_coin(coin: str) -> dict:
    t0 = time.time()
    df = load_data(coin)
    cfg = load_config(coin)
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    space = build_search_space()

    best_score = -1e18
    best_metrics = None
    best_params = None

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
                                                    s = score_candidate(m)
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
                                                        "wr": m["wr"],
                                                        "pf": m["pf"],
                                                        "max_cl": m["max_cl"],
                                                        "dd_pct": m["dd_pct"],
                                                        "ann_pct": m["ann_pct"],
                                                        "n_yr": m["n_yr"],
                                                        "params": best_params,
                                                    }, ensure_ascii=False))

    result = {
        "coin": coin,
        "elapsed_s": round(time.time() - t0, 1),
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
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()

    coins = [c.upper() for c in args.coin]
    results = {}
    for coin in coins:
        r = optimize_coin(coin)
        results[coin] = r
        if args.write and r.get("config"):
            path = ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"
            with open(path, "w", encoding="utf-8") as f:
                json.dump(r["config"], f, ensure_ascii=False, indent=2)

    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
