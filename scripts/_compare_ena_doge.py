import json
from pathlib import Path

def load_cfg(coin):
    p = Path(f'config/strategies/{coin}02_golden.json')
    return json.loads(p.read_text(encoding='utf-8'))

print("=== ENA vs DOGE 配置对比 ===\n")

for coin in ['ena', 'doge']:
    d = load_cfg(coin)
    ex = d.get('exit_rules', {})
    sig = d.get('signal', {})
    print(f"{coin.upper()}:")
    print(f"  status: {d.get('status', '-')}")
    print(f"  atr_sl_multiplier: {ex.get('atr_sl_multiplier', '-')}")
    print(f"  trailing_step: {ex.get('trailing_step', '-')}")
    print(f"  max_rr: {ex.get('max_rr', '-')}")
    print(f"  cooldown_bars: {ex.get('cooldown_bars', '-')}")
    print(f"  confirm_bars: {ex.get('confirm_bars', '-')}")
    print(f"  max_hold_bars: {ex.get('max_hold_bars', '-')}")
    print(f"  omega_range: {sig.get('omega_range', '-')}")
    print(f"  kappa_direction_filter: {sig.get('kappa_direction_filter', '-')}")
    print()

print("=== 差异分析 ===")
doge = load_cfg('doge')
ena = load_cfg('ena')

d_ex = doge.get('exit_rules', {})
e_ex = ena.get('exit_rules', {})

if d_ex.get('atr_sl_multiplier') != e_ex.get('atr_sl_multiplier'):
    print(f"ATR不同: DOGE={d_ex.get('atr_sl_multiplier')}, ENA={e_ex.get('atr_sl_multiplier')}")
if d_ex.get('max_rr') != e_ex.get('max_rr'):
    print(f"Max RR不同: DOGE={d_ex.get('max_rr')}, ENA={e_ex.get('max_rr')}")
if d_ex.get('trailing_step') != e_ex.get('trailing_step'):
    print(f"Trailing不同: DOGE={d_ex.get('trailing_step')}, ENA={e_ex.get('trailing_step')}")
