#!/usr/bin/env python3
"""
freq_wr_return_scan.py — 频率/胜率/收益率三维联合扫描
=====================================================

目标: 在不改变信号链路结构 (VPE/边缘触发) 的前提下,
对每币扫描 入场信号参数 (edge_thr / vol_max / omega_high) 与
出场参数 (atr_sl / trail / max_rr / cooldown / confirm_bars),
寻找同时满足:
    1. n_trades >= 基线 (频率不降)
    2. wr       >= 基线 (胜率不降)
    3. total_R  >= 基线 (收益不降)
且 total_R 最大的参数组合。

引擎: 快速 numba bt_v4 (与 trader 出场核心同构: ATR止损+trailing+max_rr),
用于相对寻优; 最终候选需通过 run_v5.py parity 全链路验证后才写配置。

用法:
    python scripts/lab/freq_wr_return_scan.py                # 全部币
    python scripts/lab/freq_wr_return_scan.py --coin BTC ETH # 指定币
    python scripts/lab/freq_wr_return_scan.py --report outputs/scan.json
"""

from __future__ import annotations

import argparse
import copy
import itertools
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.backtest import (  # noqa: E402
    bt_v4,
    calc_metrics,
    filter_signals_post_vpe,
    gen_edge_touch_signals,
    precompute,
    vpe_filter_signals,
)
from engine.coin_registry import COIN_MAP  # noqa: E402
from run_v5 import load_config, load_data  # noqa: E402

# ── 扫描网格 (围绕当前 golden 值的邻域, 避免激进过拟合) ──
EXIT_GRID = {
    "atr_sl": [16.0, 22.0, 28.0],
    "trail": [0.15, 0.22, 0.30],
    "max_rr": [3.0, 4.0, 5.0],
    "cooldown": [10, 25, 40],
    "confirm": [0, 4],
}
SIGNAL_GRID = {
    "edge": [0.002, 0.004, 0.008],
    "vol_max": [0.85, 1.0, 1.5],
    "omega_high": [3.0, 4.5, 900.0],
}


def _apply_env(cfg: dict) -> dict[str, str | None]:
    """与 run_v5.run_coin 一致: 将 vpe_profile/offline_env 写入环境变量"""
    prev: dict[str, str | None] = {}
    for section in ("vpe_profile", "offline_env"):
        for key, value in (cfg.get(section) or {}).items():
            if key not in prev:
                prev[key] = os.environ.get(key)
            os.environ[key] = str(value)
    return prev


def _restore_env(prev: dict[str, str | None]) -> None:
    for key, old in prev.items():
        if old is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = old


def _post_omega_bounds(cfg: dict, omega_low: float, omega_high: float) -> tuple[float, float]:
    mode = str(os.environ.get("VPE_POST_OMEGA_MODE", "range") or "range").strip().lower()
    lo_mult = float(os.environ.get("VPE_POST_OMEGA_LOW_MULT", "1.0") or 1.0)
    hi_mult = float(os.environ.get("VPE_POST_OMEGA_HIGH_MULT", "1.0") or 1.0)
    if mode in {"range", "on", "full"}:
        return omega_low * lo_mult, omega_high * hi_mult
    if mode in {"low", "low_only", "lowonly"}:
        return omega_low * lo_mult, 900.0
    return -1.0, 900.0


def build_signal_set(ind: dict, cfg: dict, edge: float, vol_max: float, omega_high: float):
    sig_cfg = cfg["signal"]
    omega_low = float(sig_cfg["omega_range"][0])
    use_kf = bool(sig_cfg.get("kappa_direction_filter", True))
    use_af = bool(sig_cfg.get("adx_filter", False))
    adx_thr = float(sig_cfg.get("adx_threshold", 25.0))
    post_lo, post_hi = _post_omega_bounds(cfg, omega_low, omega_high)
    sig_r, sig_s = gen_edge_touch_signals(ind["h_max_4h"], ind["l_min_4h"], ind["c"], edge)
    sig_r, sig_s, _ = vpe_filter_signals(
        ind["o"], ind["h"], ind["lo"], ind["c"], ind["v"], ind["regime_state"], sig_r, sig_s
    )
    sig_r, sig_s = filter_signals_post_vpe(
        sig_r, sig_s,
        ind["omega"], ind["is_event"], ind["vol_ratio"], ind["kappa_mom5"],
        ind["adx"], ind["pdi"], ind["mdi"],
        post_lo, post_hi, vol_max, use_kf, use_af, adx_thr,
    )
    return sig_r, sig_s


def run_bt(H, L, C, O, sig_r, sig_s, ex: dict, years: float, risk_pct: float, cost: float, atr_period: int):
    prs = bt_v4(
        H, L, C, O, sig_r, sig_s,
        float(ex["atr_sl"]), atr_period, float(ex["trail"]), float(ex["max_rr"]),
        int(ex["cooldown"]), int(ex["confirm"]), int(ex["max_hold"]), cost,
    )
    return calc_metrics(prs, years, risk_pct)


def dominates(m: dict, base: dict, eps_n: float = 0.999) -> bool:
    """三指标不劣: 频率/胜率/收益均 >= 基线"""
    if m is None:
        return False
    return (
        m["n_trades"] >= base["n_trades"] * eps_n
        and m["wr"] >= base["wr"] - 1e-9
        and m["total_R"] >= base["total_R"] - 1e-9
    )


def scan_coin(coin: str) -> dict | None:
    cfg = load_config(coin)
    df = load_data(coin)
    n = len(df)
    years = n / (365.25 * 24 * 20)
    H = df["high"].to_numpy().astype(np.float64)
    L = df["low"].to_numpy().astype(np.float64)
    C = df["close"].to_numpy().astype(np.float64)
    O = df["open"].to_numpy().astype(np.float64)

    prev_env = _apply_env(cfg)
    try:
        ind = precompute(df)
        cost = float(cfg["cost_model"]["total_per_side"])
        ex_cfg = cfg.get("exit_rules") or {}
        risk_pct = float(ex_cfg.get("risk_pct", 0.05))
        atr_period = int(ex_cfg.get("atr_period", 60))
        max_hold = int(ex_cfg["max_hold_bars"])

        base_sig = cfg["signal"]
        base_ex = {
            "atr_sl": float(ex_cfg["atr_sl_multiplier"]),
            "trail": float(ex_cfg["trailing_step"]),
            "max_rr": float(ex_cfg["max_rr"]),
            "cooldown": int(ex_cfg["cooldown_bars"]),
            "confirm": int(ex_cfg.get("confirm_bars", 1)),
            "max_hold": max_hold,
        }

        # 基线 (快速引擎)
        sig_r, sig_s = build_signal_set(
            ind, cfg,
            float(base_sig["edge_threshold"]),
            float(base_sig["volume_ratio_max"]),
            float(base_sig["omega_range"][1]),
        )
        base_m = run_bt(H, L, C, O, sig_r, sig_s, base_ex, years, risk_pct, cost, atr_period)
        if base_m is None:
            return {"coin": coin, "error": "baseline produced no trades"}

        best = {"metrics": base_m, "signal": None, "exit": None}

        # Phase A: 固定信号集, 扫描出场参数
        exit_keys = list(EXIT_GRID.keys())
        for combo in itertools.product(*EXIT_GRID.values()):
            ex = dict(zip(exit_keys, combo))
            ex["max_hold"] = max_hold
            m = run_bt(H, L, C, O, sig_r, sig_s, ex, years, risk_pct, cost, atr_period)
            if dominates(m, base_m) and m["total_R"] > best["metrics"]["total_R"]:
                best = {"metrics": m, "signal": None, "exit": ex}

        best_exit = best["exit"] or base_ex

        # Phase B: 用最优出场参数扫描信号参数
        for edge, vol_max, om_hi in itertools.product(
            SIGNAL_GRID["edge"], SIGNAL_GRID["vol_max"], SIGNAL_GRID["omega_high"]
        ):
            if (edge, vol_max, om_hi) == (
                float(base_sig["edge_threshold"]),
                float(base_sig["volume_ratio_max"]),
                float(base_sig["omega_range"][1]),
            ):
                continue
            sr, ss = build_signal_set(ind, cfg, edge, vol_max, om_hi)
            if len(sr) == 0:
                continue
            m = run_bt(H, L, C, O, sr, ss, best_exit, years, risk_pct, cost, atr_period)
            if dominates(m, base_m) and m["total_R"] > best["metrics"]["total_R"]:
                best = {
                    "metrics": m,
                    "signal": {"edge": edge, "vol_max": vol_max, "omega_high": om_hi},
                    "exit": best_exit,
                }

        return {
            "coin": coin,
            "years": round(years, 2),
            "baseline": base_m,
            "best_metrics": best["metrics"],
            "best_exit": {k: v for k, v in (best["exit"] or base_ex).items() if k != "max_hold"},
            "best_signal": best["signal"],
            "changed": bool(best["exit"] is not None or best["signal"] is not None),
        }
    finally:
        _restore_env(prev_env)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--coin", nargs="+", default=None)
    ap.add_argument("--report", default="outputs/freq_wr_return_scan.json")
    args = ap.parse_args()

    coins = [c.upper() for c in args.coin] if args.coin else sorted(COIN_MAP.keys())
    report: dict = {}
    for coin in coins:
        t0 = time.time()
        try:
            res = scan_coin(coin)
        except Exception as e:  # noqa: BLE001
            res = {"coin": coin, "error": str(e)}
        report[coin] = res
        if res and "error" not in res:
            b, m = res["baseline"], res["best_metrics"]
            flag = "UPGRADED" if res["changed"] else "keep"
            print(
                f"[{coin}] {flag} | n: {b['n_trades']}->{m['n_trades']} | "
                f"WR: {b['wr']*100:.1f}%->{m['wr']*100:.1f}% | "
                f"total_R: {b['total_R']:.1f}->{m['total_R']:.1f} | "
                f"ann: {b['ann_pct']:.0f}%->{m['ann_pct']:.0f}% | "
                f"exit={res['best_exit']} sig={res['best_signal']} | {time.time()-t0:.0f}s",
                flush=True,
            )
        else:
            print(f"[{coin}] ERROR: {res}", flush=True)

    out = ROOT / args.report
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[REPORT] {out}")


if __name__ == "__main__":
    main()
