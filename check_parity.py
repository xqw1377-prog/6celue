#!/usr/bin/env python3
"""核对 state_live 中已执行信号与成交的对应关系，并扫描 logs/ 下通用 replay 产物。"""

from __future__ import annotations

import json
import os

with open("state_live/state.json", encoding="utf-8") as f:
    state = json.load(f)

trades = [t for t in state.get("trades", []) if t.get("closed_at", 0) > 0]
closed_trades = trades

print("=" * 80)
print("PARITY CHECK: executed signals vs closed trades")
print("=" * 80)

signals = state.get("signals", [])
executed_signals = [s for s in signals if str(s.get("action", "")).lower() == "executed"]

matched = 0
unmatched: list[str] = []

for sig in executed_signals:
    sym = sig.get("symbol", "")
    sig_ts = float(sig.get("timestamp", 0) or 0)
    sid = str(sig.get("signal_id", ""))
    match = None
    for t in trades:
        if t.get("symbol", "") != sym:
            continue
        open_ts = float(t.get("opened_at", 0) or 0)
        if open_ts > 0 and abs(open_ts - sig_ts) < 300:
            match = t
            break
    if match:
        matched += 1
    else:
        if sid:
            unmatched.append(sid)

print(f"\nExecuted signals: {len(executed_signals)}")
print(f"Matched to trades (within 300s): {matched}")
print(f"Unmatched signal_ids: {len(unmatched)}")

if unmatched:
    print("\nUnmatched signal details (up to 10):")
    for sid in unmatched[:10]:
        for sig in executed_signals:
            if str(sig.get("signal_id", "")) == sid:
                print(
                    f"  {sig.get('symbol')}: {sig.get('signal_type')} "
                    f"@ {sig.get('entry_price')} ts={sig.get('timestamp')}"
                )
                break

print("\n### 5. REPLAY DATA CHECK (logs/) ###")
try:
    replay_files = [f for f in os.listdir("logs") if f.startswith("replay_")]
except FileNotFoundError:
    replay_files = []
print(f"Replay-like files: {len(replay_files)}")

if replay_files:
    latest_replay = sorted(replay_files)[-1]
    print(f"Latest: {latest_replay}")
    try:
        with open(os.path.join("logs", latest_replay), encoding="utf-8") as f:
            replay_data = json.load(f)
        n = len(replay_data) if isinstance(replay_data, list) else len(replay_data)
        print(f"Top-level entries: {n}")
    except (OSError, json.JSONDecodeError) as e:
        print(f"Could not read replay file: {e}")

print("\n" + "=" * 80)
print("### 6. PARITY SCORE (summary) ###")

verification_items: list[str] = []
if executed_signals:
    rate = matched / len(executed_signals) * 100
    verification_items.append(
        f"Signal→Trade match: {matched}/{len(executed_signals)} ({rate:.1f}%)"
    )
if closed_trades:
    wins = sum(1 for t in closed_trades if str(t.get("outcome", "")).lower() == "tp")
    verification_items.append(f"Closed trades: {len(closed_trades)} (TP count {wins})")

for item in verification_items:
    print(f"  {item}")

print("\nDone.")
