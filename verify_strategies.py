#!/usr/bin/env python3
"""验证所有币种策略加载正确"""
import json
from pathlib import Path

coins = ['BTC', 'ETH', 'SOL', 'BNB', 'XRP', 'DOGE', 'BCH', 'XLM', 'DASH', 'XMR', 'FET', 'ATOM', 'OP', 'ZEC', 'WLD', 'SUI', 'TAO', 'AAVE', 'ENJ', 'AVAX', 'NEAR', 'LINK']

print("="*80)
print("24 Coins Strategy Verification Report")
print("="*80)

for coin in coins:
    path = Path(f'config/strategies/{coin.lower()}02_golden.json')
    status = "OK" if path.exists() else "MISSING"
    print(f"{coin}: {status}")
    
    if path.exists():
        cfg = json.load(open(path, encoding='utf-8'))
        sig = cfg.get('signal', {})
        ex = cfg.get('exit_rules', {})
        status_field = cfg.get('status', 'unknown')
        print(f"  Omega: [{sig.get('omega_range', [])}]")
        print(f"  Edge: {sig.get('edge_threshold')}, Vol: {sig.get('volume_ratio_max')}")
        print(f"  ATR: {ex.get('atr_sl_multiplier')}, Trail: {ex.get('trailing_step')}, MaxRR: {ex.get('max_rr')}")
        print(f"  Config Status: {status_field}")
    print()

print("="*80)
print("Path: config/strategies/{coin}02_golden.json")
print("Loading: V4LiveTrader.from_config() -> trader.py line 338")
print("="*80)
