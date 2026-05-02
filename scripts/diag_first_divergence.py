#!/usr/bin/env python3
"""First divergence locator - finds the first point where live and offline diverge."""

import argparse
import json
from pathlib import Path
from datetime import datetime, timezone
from collections import Counter

ROOT = Path("C:/Users/xqw13/6celue_v5")


def load_state():
    path = ROOT / "state_live" / "state.json"
    if not path.exists():
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_compare_report(path: str):
    p = ROOT / path
    if not p.exists():
        return None
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def find_first_divergence(state: dict, compare: dict) -> list:
    """Find first divergence point between live and offline."""
    findings = []
    
    # Get live trades
    live_trades = state.get("trades", [])
    
    # Get offline summary
    summary = compare.get("summary", {})
    live_ex = summary.get("live_exchange_trades", 0)
    off_trades = summary.get("offline_trades", 0)
    
    # Count by stage
    stages = {
        "signal": 0,
        "gate": 0,
        "order": 0,
        "fill": 0,
        "close": 0,
    }
    
    reasons = []
    
    # Analyze reject reasons from compare report
    rows = compare.get("rows", [])
    for row in rows:
        live = row.get("live", {})
        top_reject = live.get("top_reject_reasons", [])
        for reason, count in top_reject:
            reasons.append((reason, count))
            
            # Categorize
            if "DuplicateOpen" in reason:
                stages["gate"] += count
            elif "BTC_MASTER_NOT_READY" in reason:
                stages["gate"] += count
            elif "StopLossPlacementFailed" in reason:
                stages["close"] += count
            elif "Omega_Below" in reason or "Volume_Ratio" in reason:
                stages["signal"] += count
            else:
                stages["gap"] = stages.get("gap", 0) + count
    
    # Count by coin
    coin_breaks = Counter()
    for t in live_trades:
        coin = t.get("symbol", "").replace("USDT", "")
        coin_breaks[coin] += 1
    
    return {
        "stages": stages,
        "reasons": sorted(reasons, key=lambda x: -x[1])[:10],
        "coin_breaks": dict(coin_breaks.most_common(10)),
        "trade_counts": {
            "live_exchange": live_ex,
            "offline": off_trades,
            "gap": max(0, live_ex - off_trades),
        },
    }


def main():
    parser = argparse.ArgumentParser(description="First divergence locator")
    parser.add_argument("--compare", type=str, default="outputs/final_compare_11_15.json", help="Compare report")
    parser.add_argument("--out", type=str, default="outputs/first_divergence.json", help="Output")
    args = parser.parse_args()
    
    state = load_state()
    compare = load_compare_report(args.compare)
    
    if not state or not compare:
        print("[ERROR] Missing state or compare report")
        return
    
    result = find_first_divergence(state, compare)
    
    print("=" * 60)
    print("First Divergence Analysis")
    print("=" * 60)
    
    tc = result["trade_counts"]
    print(f"Live exchange trades: {tc['live_exchange']}")
    print(f"Offline trades:      {tc['offline']}")
    print(f"Gap:              {tc['gap']}")
    
    print()
    print("Divergence by stage:")
    for stage, count in result["stages"].items():
        if count > 0:
            print(f"  {stage}: {count}")
    
    print()
    print("Top reject reasons:")
    for reason, count in result["reasons"][:5]:
        print(f"  {reason}: {count}")
    
    print()
    print("By coin:")
    for coin, count in result["coin_breaks"].items():
        print(f"  {coin}: {count}")
    
    # Write output
    out_path = ROOT / args.out
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "analysis": result,
        }, f, indent=2)
    
    print(f"\n[Wrote] {out_path}")


if __name__ == "__main__":
    main()