#!/usr/bin/env python3
import json
from pathlib import Path

STATE_FILE = Path(__file__).parent / "data" / "dashboard_state" / "state.json"

with open(STATE_FILE, 'r') as f:
    state = json.load(f)

print("=== State File Check ===")
print(f"Agents: {list(state.get('agents', {}).keys())}")
print(f"Trades count: {len(state.get('trades', []))}")
print(f"Signals count: {len(state.get('signals', []))}")
print(f"Omega history keys: {list(state.get('omega_history', {}).keys())}")
print(f"Price history keys: {list(state.get('price_history', {}).keys())}")

for sym in state.get('price_history', {}):
    history = state['price_history'][sym]
    print(f"\n{sym} price history: {len(history)} points")
    if history:
        print(f"  First: {history[0]}")
        print(f"  Last: {history[-1]}")
