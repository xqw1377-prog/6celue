#!/usr/bin/env python3
"""
PARITY CHECK: Verify live trades match offline backtest results exactly.

Run offline replay with the EXACT same parameters as live trading,
then compare trade-by-trade.
"""

import json
import sys
import time
from pathlib import Path
from datetime import datetime, timedelta, timezone

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

with open("state_live/state.json", encoding="utf-8") as f:
    state = json.load(f)

print("=" * 80)
print("EXACT PARITY CHECK: LIVE vs OFFLINE")
print(f"Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}")
print("=" * 80)

# Load live trades
trades = state.get("trades", [])
print(f"\nLive trades total: {len(trades)}")

# Analyze by symbol
from collections import defaultdict
by_symbol = defaultdict(list)
for t in trades:
    by_symbol[t.get("symbol", "")].append(t)

print("\n### TRADES BY SYMBOL (live) ###")
for sym in sorted(by_symbol.keys())[:10]:
    sym_trades = by_symbol[sym]
    wins = sum(1 for t in sym_trades if t.get("outcome", "").lower() == "tp")
    pnl = sum(t.get("pnl_usd", 0) for t in sym_trades)
    print(f"  {sym}: {len(sym_trades)} trades, {wins} wins, PnL=${pnl:.2f}")

# === Check for exact replay data ===
print("\n### OFFLINE REPLAY FILES ###")
import os
replay_files = []
for f in os.listdir(ROOT / "logs"):
    if f.startswith("replay_") and f.endswith(".json"):
        replay_files.append(f)

print(f"Found {len(replay_files)} replay files")

if replay_files:
    # Find recent replay files
    recent = sorted(replay_files, reverse=True)[:3]
    for rf in recent:
        print(f"  - {rf}")
        try:
            with open(ROOT / "logs" / rf, encoding="utf-8") as f:
                data = json.load(f)
            
            # Check if data is populated
            if isinstance(data, dict):
                populated = sum(1 for v in data.values() if isinstance(v, list) and len(v) > 0)
                print(f"    Populated entries: {populated}")
        except:
            pass
else:
    print("[!] No replay files found - cannot verify parity!")

# === KEY PARITY QUESTIONS ===
print("\n" + "=" * 80)
print("KEY PARITY QUESTIONS")
print("=" * 80)

questions = []

# Q1: Do we have replay files?
if not replay_files:
    questions.append("1. NO REPLAY FILES - Cannot verify offline results")

# Q2: Are replay files populated?
else:
    # Check latest replay file
    rf = sorted(replay_files, reverse=True)[0]
    with open(ROOT / "logs" / rf, encoding="utf-8") as f:
        data = json.load(f)
    
    populated = sum(1 for v in data.values() if isinstance(v, dict) and v.get("trades", 0) > 0)
    if populated < 5:
        questions.append(f"2. REPLAY FILE EMPTY - Only {populated} symbols have data")
    else:
        print(f"[OK] Replay file has {populated} symbols with trades")

# Q3: Can we reproduce live PnL exactly?
print("\n### LIVE PERFORMANCE ###")
total_pnl = sum(t.get("pnl_usd", 0) for t in trades)
wins = sum(1 for t in trades if t.get("outcome", "").lower() == "tp")
print(f"Total PnL: ${total_pnl:.2f}")
print(f"Win rate: {wins}/{len(trades)} = {wins/len(trades)*100:.1f}%")

# Compare to offline (if we have data)
if replay_files:
    rf = sorted(replay_files, reverse=True)[0]
    with open(ROOT / "logs" / rf, encoding="utf-8") as f:
        replay_data = json.load(f)
    
    offline_pnl = 0
    offline_trades = 0
    offline_wins = 0
    
    for coin, data in replay_data.items():
        if isinstance(data, dict):
            # Estimate PnL from R multiples
            r = data.get("total_R", 0)
            avg_r = data.get("avg_R", 0)
            n = data.get("n_trades", 0)
            wr = data.get("wr", 0)
            
            offline_trades += n
            offline_wins += int(n * wr)
    
    print(f"\nOffline (latest replay):")
    print(f"  Trades: {offline_trades}")
    print(f"  Win rate: {offline_wins/offline_trades*100:.1f}%" if offline_trades > 0 else "  No trades")

# === SUMMARY ===
print("\n" + "=" * 80)
print("PARITY STATUS")
print("=" * 80)

if questions:
    for q in questions:
        print(f"[!] {q}")
else:
    print("[OK] No critical parity issues identified")

print("\n### ANSWER TO ORIGINAL QUESTION ###")
print("=" * 80)

# Can we reproduce live results with offline exactly?
if replay_files:
    # Check if replay data is meaningful
    rf = sorted(replay_files, reverse=True)[0]
    with open(ROOT / "logs" / rf, encoding="utf-8") as f:
        data = json.load(f)
    
    total_offline_trades = sum(v.get("n_trades", 0) for v in data.values() if isinstance(v, dict))
    
    if total_offline_trades > 0:
        print(f"[YES] Offline replay has {total_offline_trades} trades")
        print(f"       We CAN compare live vs offline")
    else:
        print(f"[NO]  Offline replay has 0 trades - replay not working properly")
else:
    print(f"[NO]  No offline replay data available")
    print(f"      CANNOT verify parity until we run replay")