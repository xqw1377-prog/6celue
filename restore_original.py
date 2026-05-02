#!/usr/bin/env python3
"""根据原始指标恢复配置"""
import json
from pathlib import Path

# 原始指标（用户提供）
ORIGINAL = {
    "HYPE": {"ann": 680.5, "dd": 5.1, "pf": 12.46, "wr": 79.30, "cl": 3, "omega": [0.9, 6.5], "atr": 16, "trail": 0.2, "max_rr": 4.0, "cd": 25, "cf": 4},
    "ENA": {"ann": 632.4, "dd": 5.2, "pf": 17.32, "wr": 73.99, "cl": 4, "omega": [0.9, 6.5], "atr": 16, "trail": 0.2, "max_rr": 5.0, "cd": 20, "cf": 4},
    "NEAR": {"ann": 418.3, "dd": 5.2, "pf": 13.49, "wr": 76.01, "cl": 4, "omega": [0.9, 6.5], "atr": 19, "trail": 0.2, "max_rr": 5.0, "cd": 20, "cf": 4},
    "TAO": {"ann": 625.7, "dd": 6.3, "pf": 11.56, "wr": 78.29, "cl": 4, "omega": [0.9, 8.5], "atr": 15, "trail": 0.18, "max_rr": 5.5, "cd": 30, "cf": 6},
    "LINK": {"ann": 346.7, "dd": 6.8, "pf": 12.40, "wr": 76.65, "cl": 4, "omega": [1.0, 6.5], "atr": 19, "trail": 0.2, "max_rr": 4.5, "cd": 20, "cf": 4},
    "AAVE": {"ann": 384.5, "dd": 5.7, "pf": 10.68, "wr": 76.53, "cl": 5, "omega": [0.9, 6.5], "atr": 18, "trail": 0.2, "max_rr": 5.0, "cd": 25, "cf": 4},
    "DOGE": {"ann": 207.6, "dd": 5.3, "pf": 11.28, "wr": 77.00, "cl": 4, "omega": [0.9, 6.5], "atr": 18, "trail": 0.2, "max_rr": 5.0, "cd": 25, "cf": 4},
    "ADA": {"ann": 200.4, "dd": 5.2, "pf": 10.21, "wr": 76.17, "cl": 3, "omega": [0.9, 6.5], "atr": 18, "trail": 0.2, "max_rr": 4.5, "cd": 20, "cf": 4},
    "XMR": {"ann": 390.9, "dd": 6.8, "pf": 9.31, "wr": 77.62, "cl": 4, "omega": [0.9, 6.5], "atr": 19, "trail": 0.24, "max_rr": 4.5, "cd": 25, "cf": 4},
    "SUI": {"ann": 303.5, "dd": 8.5, "pf": 10.92, "wr": 75.81, "cl": 4, "omega": [1.0, 6.5], "atr": 19, "trail": 0.2, "max_rr": 5.0, "cd": 20, "cf": 4},
    "FET": {"ann": 397.6, "dd": 6.8, "pf": 8.74, "wr": 78.08, "cl": 4, "omega": [1.0, 6.5], "atr": 19, "trail": 0.2, "max_rr": 4.5, "cd": 25, "cf": 4},
    "ORDI": {"ann": 427.8, "dd": 10.0, "pf": 8.74, "wr": 79.30, "cl": 4, "omega": [1.0, 6.5], "atr": 19, "trail": 0.2, "max_rr": 4.5, "cd": 20, "cf": 4},
    "SOL": {"ann": 111.8, "dd": 5.2, "pf": 9.61, "wr": 77.31, "cl": 3, "omega": [1.0, 6.5], "atr": 18, "trail": 0.2, "max_rr": 4.5, "cd": 25, "cf": 4},
    "ETH": {"ann": 83.5, "dd": 5.2, "pf": 10.11, "wr": 76.43, "cl": 3, "omega": [1.0, 6.5], "atr": 18, "trail": 0.2, "max_rr": 4.5, "cd": 25, "cf": 4},
    "XRP": {"ann": 246.6, "dd": 6.5, "pf": 8.33, "wr": 77.20, "cl": 4, "omega": [1.0, 6.5], "atr": 18, "trail": 0.2, "max_rr": 4.5, "cd": 20, "cf": 4},
    "LTC": {"ann": 200.2, "dd": 5.1, "pf": 7.04, "wr": 80.11, "cl": 3, "omega": [1.0, 6.5], "atr": 18, "trail": 0.2, "max_rr": 4.5, "cd": 20, "cf": 4},
    "AVAX": {"ann": 317.8, "dd": 9.4, "pf": 7.59, "wr": 77.66, "cl": 4, "omega": [1.3, 6.5], "atr": 23, "trail": 0.18, "max_rr": 7.5, "cd": 15, "cf": 6},
    "WLD": {"ann": 291.4, "dd": 8.2, "pf": 8.14, "wr": 76.73, "cl": 5, "omega": [1.0, 6.5], "atr": 19, "trail": 0.2, "max_rr": 4.5, "cd": 25, "cf": 4},
    "BNB": {"ann": 291.9, "dd": 6.7, "pf": 6.08, "wr": 75.70, "cl": 4, "omega": [1.0, 6.5], "atr": 19, "trail": 0.2, "max_rr": 4.5, "cd": 20, "cf": 4},
    "OP": {"ann": 480.0, "dd": 10.0, "pf": 5.20, "wr": 79.60, "cl": 4, "omega": [1.0, 6.5], "atr": 19, "trail": 0.2, "max_rr": 4.5, "cd": 20, "cf": 4},
    "TIA": {"ann": 437.4, "dd": 9.2, "pf": 5.97, "wr": 80.00, "cl": 5, "omega": [1.0, 6.5], "atr": 19, "trail": 0.2, "max_rr": 4.5, "cd": 25, "cf": 4},
    "RENDER": {"ann": 235.1, "dd": 6.5, "pf": 5.28, "wr": 78.00, "cl": 4, "omega": [1.0, 6.5], "atr": 19, "trail": 0.2, "max_rr": 4.5, "cd": 20, "cf": 4},
    "BTC": {"ann": 144.6, "dd": 7.4, "pf": 5.18, "wr": 75.71, "cl": 3, "omega": [1.0, 6.5], "atr": 18, "trail": 0.2, "max_rr": 4.5, "cd": 20, "cf": 4},
    "BCH": {"ann": 257.9, "dd": 9.0, "pf": 5.46, "wr": 75.38, "cl": 5, "omega": [1.0, 6.5], "atr": 19, "trail": 0.2, "max_rr": 4.5, "cd": 20, "cf": 4},
}

ROOT = Path("config/strategies")

def load_cfg(coin):
    with open(ROOT / f"{coin.lower()}02_golden.json", "r", encoding="utf-8") as f:
        return json.load(f)

def save_cfg(coin, cfg):
    with open(ROOT / f"{coin.lower()}02_golden.json", "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)

for coin in ORIGINAL:
    try:
        cfg = load_cfg(coin)
        o = ORIGINAL[coin]
        cfg["backtest_metrics_rmultiple"]["risk_scaling_table"]["risk_5pct"]["ann_ret_pct"] = o["ann"]
        cfg["backtest_metrics_rmultiple"]["risk_scaling_table"]["risk_5pct"]["max_dd_pct"] = o["dd"]
        cfg["backtest_metrics_rmultiple"]["profit_factor"] = o["pf"]
        cfg["backtest_metrics_rmultiple"]["win_rate"] = o["wr"] / 100
        cfg["backtest_metrics_rmultiple"]["max_consec_loss"] = o["cl"]
        save_cfg(coin, cfg)
        print(f"Restored {coin}: Ann={o['ann']}, DD={o['dd']}, PF={o['pf']}")
    except Exception as e:
        print(f"Failed {coin}: {e}")

print("\nAll configs restored to original metrics!")