import json
import asyncio
import os

# Check pending orders that might explain the balance difference
with open("state_live/state.json", encoding="utf-8") as f:
    state = json.load(f)

bal = state.get("balance", {})
exec_events = state.get("execution_events", [])

print("=== CHECKING BALANCE DIFFERENCE ===")
print(f"total_balance:     {bal.get('total_balance')}")
print(f"available_balance: {bal.get('available_balance')}")
print(f"margin_used:       {bal.get('margin_used')}")
print(f"unrealized_pnl:    {bal.get('unrealized_pnl')}")
print(f"initial_balance:   {bal.get('initial_balance')}")
print(f"diff:              {bal.get('total_balance') - bal.get('available_balance') - bal.get('margin_used'):.2f}")

# Check pending orders (BUY/SELL that haven't filled)
pending_buys = [e for e in exec_events if e.get("stage") == "order" and e.get("event") == "NEW_ORDER" and e.get("side") == "BUY"]
pending_sells = [e for e in exec_events if e.get("stage") == "order" and e.get("event") == "NEW_ORDER" and e.get("side") == "SELL"]

print(f"\n=== PENDING ORDERS (from execution_events) ===")
print(f"Pending BUY orders:  {len(pending_buys)}")
print(f"Pending SELL orders: {len(pending_sells)}")

if pending_buys:
    print("\nRecent BUY orders:")
    for e in pending_buys[-5:]:
        print(f"  {e.get('symbol')}: {e.get('event')}")

# Check for any orders in "order" stage that might not be filled
order_events = [e for e in exec_events if e.get("stage") == "order"]
print(f"\n=== ORDER EVENTS SUMMARY ===")
print(f"Total order events: {len(order_events)}")

# Last 10 events
print("\n=== LAST 10 EXECUTION EVENTS ===")
for e in exec_events[-10:]:
    print(f"{e.get('ts'):.0f} | {e.get('stage'):12s} | {e.get('event'):15s} | {e.get('symbol'):10s} | {e.get('side'):5s}")

# Summarize by stage
stages = {}
for e in exec_events:
    s = e.get("stage", "")
    stages[s] = stages.get(s, 0) + 1

print("\n=== EVENTS BY STAGE ===")
for s, c in sorted(stages.items()):
    print(f"  {s}: {c}")