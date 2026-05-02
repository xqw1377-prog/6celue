import sys
sys.path.insert(0, "C:/Users/xqw13/6celue_v5")
from dashboard.state import StateReader

r = StateReader()
s = r.read()
if s:
    print(f"agents: {len(s.agents)}")
    print(f"balance: {s.balance.total_balance}")
else:
    print("No state")