import json
from pathlib import Path

def load_cfg(coin):
    p = Path(f'config/strategies/{coin}02_golden.json')
    return json.loads(p.read_text(encoding='utf-8'))

for coin in ['ena', 'aave']:
    d = load_cfg(coin)
    ex = d.get('exit_rules', {})
    sig = d.get('signal', {})
    print(f'\n=== {coin.upper()} ===')
    print(f"status: {d.get('status', '-')}")
    print(f"atr_sl_multiplier: {ex.get('atr_sl_multiplier', '-')}")
    print(f"trailing_step: {ex.get('trailing_step', '-')}")
    print(f"max_rr: {ex.get('max_rr', '-')}")
    print(f"cooldown_bars: {ex.get('cooldown_bars', '-')}")
    print(f"confirm_bars: {ex.get('confirm_bars', '-')}")
    print(f"max_hold_bars: {ex.get('max_hold_bars', '-')}")
    print(f"omega_range: {sig.get('omega_range', '-')}")
    print(f"risk_pct: {ex.get('risk_pct', '-')}")
