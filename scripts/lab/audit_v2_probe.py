#!/usr/bin/env python3
"""audit_v2_probe.py — 第二轮审计的定向验证探针（只读，不写配置）。

验证两个核心改进假设对 频率/胜率/总收益 的影响：
  H1: trail_step 放宽 (0.20/0.22 -> 0.30/0.35/0.40) + stage1_roi 后移
      是否以小幅胜率换取较大收益提升。
  H2: omega_high 放宽 (3~12 -> 900) 是否显著提升频率、且胜率/收益不劣。

引擎: bt_v4（快速 numba，与 trader 出场核心同构），仅用于方向性验证；
最终结论仍以 run_v5.run_coin parity 全链路为准。

用法:
    python scripts/lab/audit_v2_probe.py --coin BTC ETH ENA --report outputs/audit_v2_probe.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.backtest import bt_v4, calc_metrics, filter_signals_post_vpe, gen_edge_touch_signals, precompute, vpe_filter_signals  # noqa: E402
from run_v5 import load_config, load_data  # noqa: E402
from scripts.lab.freq_wr_return_scan import _apply_env, _restore_env, _post_omega_bounds, build_signal_set, run_bt  # noqa: E402


def base_metrics(coin: str, ind: dict, cfg: dict, H, L, C, O, years, risk_pct, cost, atr_period):
    sig_cfg = cfg["signal"]
    ex_cfg = cfg.get("exit_rules") or {}
    max_hold = int(ex_cfg["max_hold_bars"])
    sr, ss = build_signal_set(
        ind, cfg,
        float(sig_cfg["edge_threshold"]),
        float(sig_cfg["volume_ratio_max"]),
        float(sig_cfg["omega_range"][1]),
    )
    ex = {
        "atr_sl": float(ex_cfg["atr_sl_multiplier"]),
        "trail": float(ex_cfg["trailing_step"]),
        "max_rr": float(ex_cfg["max_rr"]),
        "cooldown": int(ex_cfg["cooldown_bars"]),
        "confirm": int(ex_cfg.get("confirm_bars", 1)),
        "max_hold": max_hold,
    }
    return run_bt(H, L, C, O, sr, ss, ex, years, risk_pct, cost, atr_period)


def probe_coin(coin: str) -> dict:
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
        sig_cfg = cfg["signal"]

        out = {"coin": coin, "years": round(years, 2)}

        # 基线
        base_m = base_metrics(coin, ind, cfg, H, L, C, O, years, risk_pct, cost, atr_period)
        out["baseline"] = base_m
        out["baseline_exit"] = {
            "atr_sl": float(ex_cfg["atr_sl_multiplier"]),
            "trail": float(ex_cfg["trailing_step"]),
            "max_rr": float(ex_cfg["max_rr"]),
            "cooldown": int(ex_cfg["cooldown_bars"]),
            "confirm": int(ex_cfg.get("confirm_bars", 1)),
        }
        out["baseline_omega"] = list(sig_cfg["omega_range"])

        # 基准信号集 (固定)
        sr0, ss0 = build_signal_set(
            ind, cfg,
            float(sig_cfg["edge_threshold"]),
            float(sig_cfg["volume_ratio_max"]),
            float(sig_cfg["omega_range"][1]),
        )

        # H1: trail_step 放宽 (固定信号集)
        h1 = {}
        for trail in [0.30, 0.35, 0.40]:
            ex = dict(out["baseline_exit"])
            ex["trail"] = trail
            ex["max_hold"] = max_hold
            m = run_bt(H, L, C, O, sr0, ss0, ex, years, risk_pct, cost, atr_period)
            if m:
                h1[f"trail={trail}"] = m
        out["H1_trail_loosen"] = h1

        # H2: omega_high 放宽 (固定出场参数 = 基线出场)
        h2 = {}
        for om_hi in [900.0]:
            sr, ss = build_signal_set(
                ind, cfg,
                float(sig_cfg["edge_threshold"]),
                float(sig_cfg["volume_ratio_max"]),
                om_hi,
            )
            ex = dict(out["baseline_exit"])
            ex["max_hold"] = max_hold
            m = run_bt(H, L, C, O, sr, ss, ex, years, risk_pct, cost, atr_period)
            if m:
                h2[f"omega_high={om_hi}"] = m
        out["H2_omega_hi_900"] = h2

        # H1+H2 组合
        sr9, ss9 = build_signal_set(
            ind, cfg,
            float(sig_cfg["edge_threshold"]),
            float(sig_cfg["volume_ratio_max"]),
            900.0,
        )
        ex = dict(out["baseline_exit"])
        ex["trail"] = 0.35
        ex["max_hold"] = max_hold
        m = run_bt(H, L, C, O, sr9, ss9, ex, years, risk_pct, cost, atr_period)
        if m:
            out["H1H2_combo"] = m

        return out
    finally:
        _restore_env(prev_env)


def _f(m):
    if not m:
        return "None"
    return f"n={m['n_trades']:<4} wr={m['wr']*100:5.1f}% R={m['total_R']:7.1f} ann={m['ann_pct']:6.1f}% pf={m['pf']:5.1f} dd={m['dd_pct']:4.1f}% cl={m['max_cl']}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--coin", nargs="+", default=["BTC", "ETH", "ENA"])
    ap.add_argument("--report", default="outputs/audit_v2_probe.json")
    args = ap.parse_args()
    report = {}
    for coin in args.coin:
        try:
            r = probe_coin(coin)
            report[coin] = r
            print(f"\n[{coin}] baseline  : {_f(r['baseline'])}")
            print(f"[{coin}] exit      : {r['baseline_exit']}  omega={r['baseline_omega']}")
            for k, v in r.get("H1_trail_loosen", {}).items():
                print(f"[{coin}] H1 {k:<12}: {_f(v)}")
            for k, v in r.get("H2_omega_hi_900", {}).items():
                print(f"[{coin}] H2 {k:<12}: {_f(v)}")
            if r.get("H1H2_combo"):
                print(f"[{coin}] H1H2 combo : {_f(r['H1H2_combo'])}")
        except Exception as e:  # noqa: BLE001
            report[coin] = {"error": str(e)}
            print(f"[{coin}] ERROR: {e}")
    out = ROOT / args.report
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[REPORT] {out}")


if __name__ == "__main__":
    main()
