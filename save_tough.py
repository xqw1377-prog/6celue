#!/usr/bin/env python3
"""保存 TAO/NEAR/BTC/BNB 优化后的配置"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent

RESULTS = {
    "TAO": {
        "metrics": {"wr": 0.769, "pf": 8.58, "max_cl": 5, "dd_pct": 8.0, "ann_pct": 745.5},
        "signal": {"omega_range": [0.7, 12.0], "volume_ratio_max": 0.8, "edge_threshold": 0.01, "kappa_direction_filter": False, "adx_filter": False, "adx_threshold": 25.0},
        "exit_rules": {"atr_sl_multiplier": 14.0, "atr_period": 60, "trailing_step": 0.18, "max_rr": 2.0, "cooldown_bars": 3, "confirm_bars": 2, "max_hold_bars": 1800, "risk_pct": 0.05},
    },
    "NEAR": {
        "metrics": {"wr": 0.774, "pf": 11.36, "max_cl": 4, "dd_pct": 5.2, "ann_pct": 531.5},
        "signal": {"omega_range": [0.7, 3.0], "volume_ratio_max": 0.8, "edge_threshold": 0.009, "kappa_direction_filter": True, "adx_filter": False, "adx_threshold": 25.0},
        "exit_rules": {"atr_sl_multiplier": 16.0, "atr_period": 60, "trailing_step": 0.18, "max_rr": 3.5, "cooldown_bars": 15, "confirm_bars": 5, "max_hold_bars": 2400, "risk_pct": 0.05},
    },
    "BTC": {
        "metrics": {"wr": 0.735, "pf": 5.91, "max_cl": 4, "dd_pct": 7.8, "ann_pct": 192.5},
        "signal": {"omega_range": [0.5, 4.0], "volume_ratio_max": 1.0, "edge_threshold": 0.005, "kappa_direction_filter": True, "adx_filter": False, "adx_threshold": 25.0},
        "exit_rules": {"atr_sl_multiplier": 30.0, "atr_period": 60, "trailing_step": 0.25, "max_rr": 4.0, "cooldown_bars": 5, "confirm_bars": 8, "max_hold_bars": 2880, "risk_pct": 0.06},
    },
    "BNB": {
        "metrics": {"wr": 0.753, "pf": 6.32, "max_cl": 5, "dd_pct": 7.7, "ann_pct": 247.6},
        "signal": {"omega_range": [0.8, 8.0], "volume_ratio_max": 0.3, "edge_threshold": 0.006, "kappa_direction_filter": False, "adx_filter": False, "adx_threshold": 25.0},
        "exit_rules": {"atr_sl_multiplier": 25.0, "atr_period": 60, "trailing_step": 0.2, "max_rr": 5.0, "cooldown_bars": 25, "confirm_bars": 3, "max_hold_bars": 1800, "risk_pct": 0.05},
    },
}

def load_cfg(coin):
    path = ROOT / f"config/strategies/{coin.lower()}02_golden.json"
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def save(coin):
    cfg = load_cfg(coin)
    res = RESULTS[coin]
    cfg["signal"] = res["signal"]
    cfg["exit_rules"] = res["exit_rules"]
    cfg["backtest_metrics_rmultiple"]["profit_factor"] = res["metrics"]["pf"]
    cfg["backtest_metrics_rmultiple"]["win_rate"] = res["metrics"]["wr"]
    cfg["backtest_metrics_rmultiple"]["max_consec_loss"] = res["metrics"]["max_cl"]
    cfg["backtest_metrics_rmultiple"]["risk_scaling_table"]["risk_5pct"]["ann_ret_pct"] = res["metrics"]["ann_pct"]
    cfg["backtest_metrics_rmultiple"]["risk_scaling_table"]["risk_5pct"]["max_dd_pct"] = res["metrics"]["dd_pct"]
    path = ROOT / f"config/strategies/{coin.lower()}02_golden.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    print(f"Saved {coin}")

if __name__ == "__main__":
    for coin in RESULTS:
        save(coin)
    print("Done!")