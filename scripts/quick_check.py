#!/usr/bin/env python3
import argparse
import json
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path("C:/Users/xqw13/6celue_v5")


def load_state():
    path = ROOT / "state_live" / "state.json"
    if not path.exists():
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", type=str, default="outputs/final_compare_11_15.json")
    args = parser.parse_args()
    
    state = load_state()
    if not state:
        print("[ERROR]")
        return
    
    live_trades = [t for t in state.get("trades", []) if not t.get("invalid_for_parity", False)]
    print(f"Live (valid): {len(live_trades)}")
    
    # Check with position_lifecycle_id
    linked = sum(1 for t in live_trades if t.get("position_lifecycle_id") or t.get("open_client_order_id"))
    print(f"Linked with lifecycle ID: {linked}")
    
    if linked > 0:
        print(f"Linked rate: {linked/len(live_trades)*100:.1f}%")
    
    # Check missing fields count
    missing = sum(1 for t in live_trades if not t.get("open_client_order_id"))
    print(f"Missing open_client_order_id: {missing}")


if __name__ == "__main__":
    main()