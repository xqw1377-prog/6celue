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


def run_metrics(ind: dict, years: float, sig_cfg: dict, ex_cfg: dict, cost: float) -> dict | None:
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


def targets_from_cfg(cfg: dict) -> dict | None:
    m = cfg.get("backtest_metrics_rmultiple") or {}
    rs = (m.get("risk_scaling_table") or {}).get("risk_5pct") or {}
    try:
        wr = float(m["win_rate"])
        pf = float(m["profit_factor"])
        cl = int(m["max_consec_loss"])
        dd = float(rs["max_dd_pct"])
        return {"wr": wr, "pf": pf, "cl": cl, "dd": dd}
    except Exception:
        return None


def build_wide_space(base_sig: dict, base_ex: dict) -> tuple[dict, dict]:
    sig_space = {
        "omega_low": sorted(set([0.9, 1.0, 1.1, 1.2, 1.4, 1.6, 1.8, 2.0, float(base_sig["omega_low"])])),
        "omega_high": sorted(set([3.0, 3.5, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, float(base_sig["omega_high"])])),
        "vol_max": sorted(set([0.2, 0.25, 0.3, 0.35, 0.4, 0.5, 0.6, 0.7, float(base_sig["vol_max"])])),
        "edge": sorted(set([0.003, 0.0032, 0.004, 0.005, 0.0054, 0.006, 0.0066, 0.0078, float(base_sig["edge"])])),
    }
    ex_space = {
        "atr_sl": sorted(set([15.0, 16.0, 18.0, 20.0, 21.0, 22.0, 25.0, 30.0, float(base_ex["atr_sl"])])),
        "trail": sorted(set([0.18, 0.2, 0.22, 0.25, 0.3, 0.35, float(base_ex["trail"])])),
        "max_rr": sorted(set([2.0, 2.5, 3.0, 4.0, 5.0, 5.5, 6.0, 7.0, 8.0, float(base_ex["max_rr"])])),
        "cooldown": sorted(set([10, 15, 20, 25, 30, 35, int(base_ex["cooldown"])])),
        "confirm": sorted(set([1, 2, 3, 4, 5, int(base_ex["confirm"])])),
        "max_hold": sorted(set([960, 1200, 1440, 1920, 2160, int(base_ex["max_hold"])])),
    }
    return sig_space, ex_space


def optimize_coin(coin: str, iters: int, min_trades: int, stop_first: bool) -> dict:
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

    target = targets_from_cfg(cfg)
    base = run_metrics(ind, years, base_sig, base_ex, cost)
    if not base:
        raise RuntimeError(f"baseline backtest failed for {coin}")
    if not target:
        target = {"wr": float(base["wr"]), "pf": float(base["pf"]), "cl": int(base["max_cl"]), "dd": float(base["dd_pct"])}

    sig_space, ex_space = build_wide_space(base_sig, base_ex)

    best = None
    best_score = -1e18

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

        m = run_metrics(ind, years, trial_sig, trial_ex, cost)
        if not m:
            continue
        if int(m["n_trades"]) < min_trades:
            continue

        if float(m["wr"]) < float(target["wr"]):
            continue
        if float(m["pf"]) < float(target["pf"]):
            continue
        if int(m["max_cl"]) > int(target["cl"]):
            continue
        if float(m["dd_pct"]) > float(target["dd"]):
            continue

        improved = (
            float(m["wr"]) > float(target["wr"])
            or float(m["pf"]) > float(target["pf"])
            or int(m["max_cl"]) < int(target["cl"])
            or float(m["dd_pct"]) < float(target["dd"])
        )
        score = (
            (float(m["wr"]) - float(target["wr"])) * 100.0
            + (float(m["pf"]) - float(target["pf"])) * 2.0
            + (float(target["dd"]) - float(m["dd_pct"])) * 0.8
            + (int(target["cl"]) - int(m["max_cl"])) * 1.2
            + float(m["r_dd"]) * 0.05
        )
        if score <= best_score:
            continue
        best_score = score
        best = {"metrics": m, "signal": trial_sig, "exit": trial_ex, "score": score}
        if stop_first and improved:
            break

    return {
        "coin": coin,
        "target": target,
        "baseline": base,
        "best": best,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Strict-target optimizer (WR/PF/CL/DD must not degrade vs target).")
    parser.add_argument("--coin", nargs="+", required=True)
    parser.add_argument("--iters", type=int, default=15000)
    parser.add_argument("--min-trades", type=int, default=200)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--stop-first", action="store_true")
    args = parser.parse_args()

    random.seed(args.seed)
    t0 = time.time()
    results = {}
    for coin in [c.upper() for c in args.coin]:
        c0 = time.time()
        r = optimize_coin(coin, args.iters, args.min_trades, args.stop_first)
        results[coin] = r
        tgt = r["target"]
        b = r["baseline"]
        best = r["best"]["metrics"] if r["best"] else None
        if best:
            print(
                f"[{coin}] OK "
                f"tgt WR={tgt['wr']*100:.2f}% PF={tgt['pf']:.2f} CL<={tgt['cl']} DD<={tgt['dd']:.2f}% | "
                f"best WR={best['wr']*100:.2f}% PF={best['pf']:.2f} CL={best['max_cl']} DD={best['dd_pct']:.2f}% "
                f"({time.time()-c0:.1f}s)"
            )
        else:
            print(
                f"[{coin}] NOT_FOUND "
                f"tgt WR={tgt['wr']*100:.2f}% PF={tgt['pf']:.2f} CL<={tgt['cl']} DD<={tgt['dd']:.2f}% | "
                f"baseline WR={b['wr']*100:.2f}% PF={b['pf']:.2f} CL={b['max_cl']} DD={b['dd_pct']:.2f}% "
                f"({time.time()-c0:.1f}s)"
            )

    print(f"TOTAL {time.time()-t0:.1f}s")
    print("RESULT_JSON=" + json.dumps(results, ensure_ascii=False))


if __name__ == "__main__":
    main()
