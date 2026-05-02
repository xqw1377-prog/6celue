#!/usr/bin/env python3
"""恢复到原始配置并验证"""
import json
from pathlib import Path

ORIGINAL = {
    "HYPE": {"ann": 680.5, "dd": 5.1, "pf": 12.46, "wr": 79.30, "cl": 3},
    "ENA": {"ann": 632.4, "dd": 5.2, "pf": 17.32, "wr": 73.99, "cl": 4},
    "NEAR": {"ann": 418.3, "dd": 5.2, "pf": 13.49, "wr": 76.01, "cl": 4},
    "TAO": {"ann": 625.7, "dd": 6.3, "pf": 11.56, "wr": 78.29, "cl": 4},
    "LINK": {"ann": 346.7, "dd": 6.8, "pf": 12.40, "wr": 76.65, "cl": 4},
    "AAVE": {"ann": 384.5, "dd": 5.7, "pf": 10.68, "wr": 76.53, "cl": 5},
    "DOGE": {"ann": 207.6, "dd": 5.3, "pf": 11.28, "wr": 77.00, "cl": 4},
    "ADA": {"ann": 200.4, "dd": 5.2, "pf": 10.21, "wr": 76.17, "cl": 3},
    "XMR": {"ann": 390.9, "dd": 6.8, "pf": 9.31, "wr": 77.62, "cl": 4},
    "SUI": {"ann": 303.5, "dd": 8.5, "pf": 10.92, "wr": 75.81, "cl": 4},
    "FET": {"ann": 397.6, "dd": 6.8, "pf": 8.74, "wr": 78.08, "cl": 4},
    "ORDI": {"ann": 427.8, "dd": 10.0, "pf": 8.74, "wr": 79.30, "cl": 4},
    "SOL": {"ann": 111.8, "dd": 5.2, "pf": 9.61, "wr": 77.31, "cl": 3},
    "ETH": {"ann": 83.5, "dd": 5.2, "pf": 10.11, "wr": 76.43, "cl": 3},
    "XRP": {"ann": 246.6, "dd": 6.5, "pf": 8.33, "wr": 77.20, "cl": 4},
    "LTC": {"ann": 200.2, "dd": 5.1, "pf": 7.04, "wr": 80.11, "cl": 3},
    "AVAX": {"ann": 317.8, "dd": 9.4, "pf": 7.59, "wr": 77.66, "cl": 4},
    "WLD": {"ann": 291.4, "dd": 8.2, "pf": 8.14, "wr": 76.73, "cl": 5},
    "BNB": {"ann": 291.9, "dd": 6.7, "pf": 6.08, "wr": 75.70, "cl": 4},
    "OP": {"ann": 480.0, "dd": 10.0, "pf": 5.20, "wr": 79.60, "cl": 4},
    "TIA": {"ann": 437.4, "dd": 9.2, "pf": 5.97, "wr": 80.00, "cl": 5},
    "RENDER": {"ann": 235.1, "dd": 6.5, "pf": 5.28, "wr": 78.00, "cl": 4},
    "BTC": {"ann": 144.6, "dd": 7.4, "pf": 5.18, "wr": 75.71, "cl": 3},
    "BCH": {"ann": 257.9, "dd": 9.0, "pf": 5.46, "wr": 75.38, "cl": 5},
}

# 币种分类
DD_HIGH = ["OP", "ORDI", "AVAX", "WLD", "BCH", "TIA", "SUI", "BNB"]  # DD >= 8%
ANN_LOW = ["SOL", "ETH", "BTC"]  # Ann 偏低
NEEDS_IMPROVE = ["AAVE", "BNB"]  # DD 略高但可优化

print("问题币种分析：")
print("=" * 80)
for coin in list(DD_HIGH) + ANN_LOW:
    orig = ORIGINAL[coin]
    print(f"{coin}: Ann={orig['ann']:.0f}%, DD={orig['dd']:.1f}%, PF={orig['pf']:.2f}")
print("=" * 80)