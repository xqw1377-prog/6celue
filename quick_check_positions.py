import json

with open("state_live/state.json", encoding="utf-8") as f:
    state = json.load(f)

print("=== AGENTS WITH OPEN POSITIONS ===")
agents = state.get("agents", {})
for sym, agent in sorted(agents.items()):
    if agent.get("position_open"):
        print(f"{sym}: side={agent.get('position_side')}, entry={agent.get('position_entry')}, qty={agent.get('position_qty')}")

print("\n=== EXCHANGE POSITIONS ===")
ex = state.get("exchange_positions", {})
for sym, pos in sorted(ex.items()):
    if abs(pos.get("quantity", 0)) > 1e-12:
        print(f"{sym}: side={pos.get('side')}, qty={pos.get('quantity')}, entry={pos.get('entry_price')}")

print("\n=== TRADES WITH outcome='open' ===")
trades = state.get("trades", [])
open_trades = [t for t in trades if t.get("outcome", "").lower() == "open"]
print(f"Count: {len(open_trades)}")
for t in open_trades:
    print(f"  {t.get('symbol')}: {t.get('side')} @ {t.get('entry_price')}")

print("\n=== BALANCE ===")
bal = state.get("balance", {})
print(f"total_balance: {bal.get('total_balance')}")
print(f"available_balance: {bal.get('available_balance')}")
print(f"margin_used: {bal.get('margin_used')}")
print(f"unrealized_pnl: {bal.get('unrealized_pnl')}")
print(f"initial_balance: {bal.get('initial_balance')}")

print("\n=== CHECKING SIDE MATCH ===")
ex_open = {k for k, v in ex.items() if abs(v.get("quantity", 0)) > 1e-12}
ag_open = {k for k, v in agents.items() if v.get("position_open")}
common = ex_open & ag_open
for sym in common:
    ex_side = ex[sym].get("side", "").upper()
    ag_side = agents[sym].get("position_side", "").upper()
    if ex_side != ag_side:
        print(f"MISMATCH: {sym} - exchange={ex_side}, dashboard={ag_side}")
    else:
        print(f"OK: {sym} - {ex_side}")