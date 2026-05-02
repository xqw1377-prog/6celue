#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import polars as pl

from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics_compound

ROOT = Path(__file__).resolve().parent


@dataclass(frozen=True)
class ExitParams:
    atr_sl: float
    trail: float
    max_rr: float
    cooldown: int
    confirm: int
    max_hold: int


@dataclass(frozen=True)
class SignalParams:
    omega_low: float
    omega_high: float
    edge: float
    vol_max: float
    use_kappa: bool
    use_adx: bool = False
    adx_threshold: float = 25.0


def load_data(coin: str) -> pl.DataFrame:
    data_file = ROOT / "data" / f"{coin.lower()}_futures_3m_4y.parquet"
    if not data_file.exists():
        raise FileNotFoundError(f"数据文件不存在: {data_file}")
    return pl.read_parquet(data_file)


def load_base_config(coin: str) -> dict:
    cfg_file = ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"
    if not cfg_file.exists():
        raise FileNotFoundError(f"配置文件不存在: {cfg_file}")
    with open(cfg_file, "r", encoding="utf-8") as f:
        return json.load(f)


def score_high_wr(metrics: dict | None) -> float:
    """High win rate optimized scoring (>60% WR, max_cl < 6, DD < 20%)"""
    if not metrics:
        return -1e18
    cagr = float(metrics.get("cagr_pct", 0.0))
    dd = float(metrics.get("max_dd_pct", 1e9))
    wr = float(metrics.get("wr", 0.0))
    pf = float(metrics.get("pf", 0.0))
    n_yr = float(metrics.get("n_yr", 0.0))
    max_cl = int(metrics.get("max_cl", 999))

    if n_yr < 100:
        return -1e18
    if dd <= 1e-12 or dd > 25:
        return -1e18
    if wr < 0.58:
        return -1e18 * (1 + (0.58 - wr) * 5)
    if max_cl > 5:
        return -1e18 * (1 + (max_cl - 4) * 2)

    wr_bonus = (wr - 0.58) * 100
    cl_bonus = (6 - max_cl) * 10
    cagr_norm = min(cagr / 500.0, 100)
    pf_bonus = min(pf, 15) / 10.0
    dd_penalty = max(0, (20 - dd)) / 10.0

    return (wr_bonus + cl_bonus) * cagr_norm * pf_bonus * (1 + dd_penalty)


def score(metrics: dict | None) -> float:
    if not metrics:
        return -1e18
    cagr = float(metrics.get("cagr_pct", 0.0))
    dd = float(metrics.get("max_dd_pct", 1e9))
    wr = float(metrics.get("wr", 0.0))
    pf = float(metrics.get("pf", 0.0))
    n_yr = float(metrics.get("n_yr", 0.0))

    if n_yr < 120:
        return -1e18
    if dd <= 1e-12:
        return -1e18

    ret_dd = cagr / dd
    return ret_dd * (1.0 + (wr - 0.5) * 2.0) * (1.0 + min(pf, 10.0) / 20.0)


def run_once(ind: dict, years: float, risk_pct: float, cost_per_side: float, atr_period: int, sig: SignalParams, ex: ExitParams) -> dict | None:
    sig_r, sig_s = gen_signals(
        ind["omega"],
        ind["is_event"],
        ind["vol_ratio"],
        ind["h_max_4h"],
        ind["l_min_4h"],
        ind["kappa_mom5"],
        ind["c"],
        ind["adx"],
        ind["pdi"],
        ind["mdi"],
        sig.omega_low,
        sig.omega_high,
        sig.vol_max,
        sig.edge,
        sig.use_kappa,
        sig.use_adx,
        sig.adx_threshold,
    )

    prs = bt_v4(
        ind["h"],
        ind["lo"],
        ind["c"],
        ind["o"],
        sig_r,
        sig_s,
        ex.atr_sl,
        atr_period,
        ex.trail,
        ex.max_rr,
        ex.cooldown,
        ex.confirm,
        ex.max_hold,
        cost_per_side,
    )

    return calc_metrics_compound(prs, years, risk_pct)


def optimize_coin(coin: str, risk_pct: float = 0.05, score_func=None) -> dict:
    if score_func is None:
        score_func = score
    
    base_cfg = load_base_config(coin)

    cost_per_side = float(base_cfg["cost_model"]["total_per_side"])

    sig0 = base_cfg["signal"]
    ex0 = base_cfg.get("exit_rules") or base_cfg.get("exit") or {}
    risk_cfg = base_cfg.get("risk") or {}

    atr_period = int(ex0.get("atr_period", 60))

    base_sig = SignalParams(
        omega_low=float(sig0["omega_range"][0]),
        omega_high=float(sig0["omega_range"][1]),
        edge=float(sig0["edge_threshold"]),
        vol_max=float(sig0["volume_ratio_max"]),
        use_kappa=bool(sig0["kappa_direction_filter"]),
        use_adx=bool(sig0.get("adx_filter", False)),
        adx_threshold=float(sig0.get("adx_threshold", 25.0)),
    )

    base_exit = ExitParams(
        atr_sl=float(ex0.get("atr_sl_multiplier", ex0.get("atr_sl", 12.0))),
        trail=float(ex0.get("trailing_step", 0.6)),
        max_rr=float(ex0.get("max_rr", 10.0)),
        cooldown=int(ex0.get("cooldown_bars", 5)),
        confirm=int(ex0.get("confirm_bars", 1)),
        max_hold=int(ex0.get("max_hold_bars", 480)),
    )

    df = load_data(coin)
    years = len(df) / (365.25 * 24 * 20)
    ind = precompute(df)

    exit_grid = []
    for atr_sl in (10.0, 12.0, 15.0):
        for trail in (0.2, 0.3, 0.4, 0.5, 0.7):
            for max_rr in (4.0, 5.0, 6.0, 8.0, 10.0):
                for cooldown in (3, 5, 8, 10, 15):
                    for confirm in (1, 2):
                        for max_hold in (720, 960):
                            exit_grid.append(ExitParams(atr_sl, trail, max_rr, cooldown, confirm, max_hold))

    wide_sig = SignalParams(omega_low=1.4, omega_high=999.0, edge=0.005, vol_max=0.6, use_kappa=False, use_adx=False, adx_threshold=25.0)
    
    best_exit = base_exit
    best_exit_m = None
    best_exit_score = -1e18

    t0 = time.time()
    for ex in exit_grid:
        m = run_once(ind, years, risk_pct, cost_per_side, atr_period, wide_sig, ex)
        s = score_func(m)
        if s > best_exit_score:
            best_exit_score = s
            best_exit = ex
            best_exit_m = m

    signal_grid = []
    for omega_low in (1.4, 1.6, 1.8, 2.0, 2.5):
        for omega_high in (5.0, 8.0, 999.0):
            if omega_high <= omega_low:
                continue
            for edge in (0.004, 0.005, 0.006, 0.007, 0.008, 0.010):
                for vol_max in (0.3, 0.5, 0.6):
                    for use_kappa in (False, True):
                        for use_adx in (False, True):
                            if use_adx:
                                for adx_threshold in (20.0, 25.0, 30.0):
                                    signal_grid.append(SignalParams(omega_low, omega_high, edge, vol_max, use_kappa, use_adx, adx_threshold))
                            else:
                                signal_grid.append(SignalParams(omega_low, omega_high, edge, vol_max, use_kappa, use_adx, 25.0))

    best_sig = base_sig
    best_sig_m = None
    best_sig_score = -1e18

    for sig in signal_grid:
        m = run_once(ind, years, risk_pct, cost_per_side, atr_period, sig, best_exit)
        s = score_func(m)
        if s > best_sig_score:
            best_sig_score = s
            best_sig = sig
            best_sig_m = m

    elapsed = time.time() - t0

    out_cfg = dict(base_cfg)
    out_cfg["signal"] = {
        "omega_range": [round(best_sig.omega_low, 3), round(best_sig.omega_high, 3)],
        "edge_threshold": round(best_sig.edge, 6),
        "kappa_direction_filter": bool(best_sig.use_kappa),
        "adx_filter": bool(best_sig.use_adx),
        "adx_threshold": round(best_sig.adx_threshold, 3),
        "volume_ratio_max": round(best_sig.vol_max, 3),
    }
    out_cfg["exit_rules"] = {
        "atr_sl_multiplier": round(best_exit.atr_sl, 3),
        "atr_period": int(atr_period),
        "trailing_step": round(best_exit.trail, 3),
        "max_rr": round(best_exit.max_rr, 3),
        "cooldown_bars": int(best_exit.cooldown),
        "confirm_bars": int(best_exit.confirm),
        "max_hold_bars": int(best_exit.max_hold),
        "risk_pct": float(ex0.get("risk_pct", risk_cfg.get("risk_pct", risk_pct))),
    }

    best_m = best_sig_m
    if best_m is None:
        best_m = run_once(ind, years, risk_pct, cost_per_side, atr_period, best_sig, best_exit)

    return {
        "coin": coin,
        "elapsed_s": round(elapsed, 1),
        "best_exit": best_exit,
        "best_signal": best_sig,
        "metrics": best_m,
        "config": out_cfg,
        "stage1_metrics": best_exit_m,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="V5 独立参数优化 (复利口径)")
    parser.add_argument("--coin", nargs="+", required=True)
    parser.add_argument("--risk", type=float, default=0.05)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--high-wr", action="store_true", help="High WR optimization (target 60+ pct)")
    args = parser.parse_args()

    coins = [c.upper() for c in args.coin]
    score_func = score_high_wr if args.high_wr else score

    results = {}
    for coin in coins:
        r = optimize_coin(coin, risk_pct=float(args.risk), score_func=score_func)
        results[coin] = {
            "elapsed_s": r["elapsed_s"],
            "metrics": r["metrics"],
            "best_exit": {
                "atr_sl": r["best_exit"].atr_sl,
                "trail": r["best_exit"].trail,
                "max_rr": r["best_exit"].max_rr,
                "cooldown": r["best_exit"].cooldown,
                "confirm": r["best_exit"].confirm,
                "max_hold": r["best_exit"].max_hold,
            },
            "best_signal": {
                "omega_low": r["best_signal"].omega_low,
                "omega_high": r["best_signal"].omega_high,
                "edge": r["best_signal"].edge,
                "vol_max": r["best_signal"].vol_max,
                "use_kappa": r["best_signal"].use_kappa,
                "use_adx": r["best_signal"].use_adx,
                "adx_threshold": r["best_signal"].adx_threshold,
            },
        }

        if args.write:
            out_cfg = r["config"]
            out_path = ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(out_cfg, f, ensure_ascii=False, indent=2)

    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
