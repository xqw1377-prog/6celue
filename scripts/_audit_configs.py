import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
coins = ['ena','aave','ordi','doge','ada','fet','hype','tao','near','link','xmr','sui']
print(f"{'Coin':<6} {'Status':<26} {'Omega':<14} {'Kappa':<6} {'ATR':<5} {'Trail':<6} {'MaxRR':<6} {'CD':<3} {'Conf':<5} {'MaxHold':<8}")
print('-'*95)
for c in coins:
    p = ROOT / 'config' / 'strategies' / f'{c}02_golden.json'
    d = json.loads(p.read_text(encoding='utf-8'))
    sig = d.get('signal', {})
    ex = d.get('exit_rules', {})
    status = d.get('status', '-')
    omega = sig.get('omega_range', '-')
    kappa = sig.get('kappa_direction_filter', '-')
    atr = ex.get('atr_sl_multiplier', '-')
    trail = ex.get('trailing_step', '-')
    maxrr = ex.get('max_rr', '-')
    cd = ex.get('cooldown_bars', '-')
    conf = ex.get('confirm_bars', '-')
    mh = ex.get('max_hold_bars', '-')
    print(f"{c.upper():<6} {str(status)[:26]:<26} {str(omega):<14} {str(kappa):<6} {str(atr):<5} {str(trail):<6} {str(maxrr):<6} {str(cd):<3} {str(conf):<5} {str(mh):<8}")
