#!/usr/bin/env python3
"""保存优化后的配置"""
import json
from pathlib import Path

RESULTS = {
    "AVAX": {
        "metrics": {"wr": 0.7542, "pf": 11.34, "max_cl": 4, "dd_pct": 7.1, "ann_pct": 375.6},
        "signal": {"omega_range": [1.0, 12.0], "volume_ratio_max": 0.45, "edge_threshold": 0.0045, "kappa_direction_filter": False, "adx_filter": False, "adx_threshold": 25.0},
        "exit_rules": {"atr_sl_multiplier": 21.0, "atr_period": 60, "trailing_step": 0.22, "max_rr": 3.0, "cooldown_bars": 3, "confirm_bars": 4, "max_hold_bars": 2400, "risk_pct": 0.05},
    },
    "WLD": {
        "metrics": {"wr": 0.7713, "pf": 15.13, "max_cl": 4, "dd_pct": 6.1, "ann_pct": 443.5},
        "signal": {"omega_range": [0.7, 3.5], "volume_ratio_max": 0.8, "edge_threshold": 0.00486, "kappa_direction_filter": False, "adx_filter": False, "adx_threshold": 25.0},
        "exit_rules": {"atr_sl_multiplier": 20.0, "atr_period": 60, "trailing_step": 0.2, "max_rr": 4.5, "cooldown_bars": 25, "confirm_bars": 8, "max_hold_bars": 3600, "risk_pct": 0.06},
    },
    "OP": {
        "metrics": {"wr": 0.7588, "pf": 5.89, "max_cl": 5, "dd_pct": 11.0, "ann_pct": 669.9},
        "signal": {"omega_range": [2.2, 999.0], "volume_ratio_max": 0.5, "edge_threshold": 0.0078, "kappa_direction_filter": True, "adx_filter": False, "adx_threshold": 25.0},
        "exit_rules": {"atr_sl_multiplier": 12.0, "atr_period": 60, "trailing_step": 0.18, "max_rr": 5.5, "cooldown_bars": 20, "confirm_bars": 8, "max_hold_bars": 3600, "risk_pct": 0.06},
    },
    "TIA": {
        "metrics": {"wr": 0.7915, "pf": 7.25, "max_cl": 4, "dd_pct": 7.2, "ann_pct": 436.7},
        "signal": {"omega_range": [0.8, 8.5], "volume_ratio_max": 0.8, "edge_threshold": 0.0078, "kappa_direction_filter": False, "adx_filter": False, "adx_threshold": 25.0},
        "exit_rules": {"atr_sl_multiplier": 15.0, "atr_period": 60, "trailing_step": 0.16, "max_rr": 5.0, "cooldown_bars": 30, "confirm_bars": 1, "max_hold_bars": 1920, "risk_pct": 0.04},
    },
    "RENDER": {
        "metrics": {"wr": 0.7821, "pf": 8.81, "max_cl": 4, "dd_pct": 5.2, "ann_pct": 355.5},
        "signal": {"omega_range": [1.1, 7.0], "volume_ratio_max": 0.7, "edge_threshold": 0.00486, "kappa_direction_filter": False, "adx_filter": True, "adx_threshold": 25.0},
        "exit_rules": {"atr_sl_multiplier": 19.0, "atr_period": 60, "trailing_step": 0.15, "max_rr": 2.5, "cooldown_bars": 8, "confirm_bars": 1, "max_hold_bars": 2880, "risk_pct": 0.05},
    },
    "BCH": {
        "metrics": {"wr": 0.742, "pf": 7.98, "max_cl": 5, "dd_pct": 6.9, "ann_pct": 276.8},
        "signal": {"omega_range": [1.4, 5.0], "volume_ratio_max": 0.8, "edge_threshold": 0.005, "kappa_direction_filter": True, "adx_filter": True, "adx_threshold": 25.0},
        "exit_rules": {"atr_sl_multiplier": 18.0, "atr_period": 60, "trailing_step": 0.23, "max_rr": 3.5, "cooldown_bars": 40, "confirm_bars": 1, "max_hold_bars": 2400, "risk_pct": 0.04},
    },
}

def save_optimized_config(coin: str):
    path = Path(f"config/strategies/{coin.lower()}02_golden.json")
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    res = RESULTS[coin]
    cfg["signal"] = res["signal"]
    cfg["exit_rules"] = res["exit_rules"]
    cfg["backtest_metrics_rmultiple"]["profit_factor"] = res["metrics"]["pf"]
    cfg["backtest_metrics_rmultiple"]["win_rate"] = res["metrics"]["wr"]
    cfg["backtest_metrics_rmultiple"]["max_consec_loss"] = res["metrics"]["max_cl"]
    cfg["backtest_metrics_rmultiple"]["risk_scaling_table"]["risk_5pct"]["ann_ret_pct"] = res["metrics"]["ann_pct"]
    cfg["backtest_metrics_rmultiple"]["risk_scaling_table"]["risk_5pct"]["max_dd_pct"] = res["metrics"]["dd_pct"]

    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    print(f"Saved {coin}")

if __name__ == "__main__":
    for coin in RESULTS:
        save_optimized_config(coin)
    print("Done!")