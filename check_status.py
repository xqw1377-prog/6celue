#!/usr/bin/env python3
import json
from pathlib import Path

state_path = Path('C:/Users/xqw13/AppData/Local/6celue/dashboard_state/state.json')
if state_path.exists():
    data = json.load(open(state_path, encoding='utf-8'))
    agents = data.get('agents', {})
    print('=== System Status ===')
    print(f'Agents count: {len(agents)}')
    print(f'Allocation mode: {data.get("allocation_mode", "unknown")}')
    
    # Check agent statuses
    ready_count = sum(1 for a in agents.values() if a.get('ready'))
    pos_open = sum(1 for a in agents.values() if a.get('position_open'))
    print(f'Ready agents: {ready_count}/{len(agents)}')
    print(f'Open positions: {pos_open}')
    
    # Show some agent omega values
    print()
    print('=== Agent Omega Values ===')
    for sym, agent in list(agents.items())[:6]:
        omega = agent.get('omega', 0)
        ready = agent.get('ready', False)
        pos = agent.get('position_open', False)
        print(f'{sym}: Omega={omega:.2f}, Ready={ready}, Pos={pos}')
else:
    print('state.json not found')
