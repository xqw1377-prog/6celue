#!/usr/bin/env python3
import json
import os
from pathlib import Path

# Use same STATE_DIR as dashboard/state.py
_v5_state_dir = os.environ.get("V5_STATE_DIR")
if _v5_state_dir:
    STATE_DIR = Path(_v5_state_dir)
else:
    _local_appdata = os.environ.get("LOCALAPPDATA")
    if _local_appdata:
        _base = Path(_local_appdata)
    else:
        _base = Path.home() / "AppData" / "Local"
    STATE_DIR = _base / "6celue" / "dashboard_state"

STATE_FILE = STATE_DIR / "state.json"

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
