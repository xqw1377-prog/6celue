import run_v5
import copy

# Just check one parameter change for ETH
cfg = run_v5.load_config('ETH')
ex = cfg.get('exit_rules', {})

# Try higher max_rr
ex['max_rr'] = 2.0

m = run_v5.run_coin('ETH', verbose=False, cfg=cfg)
print(f'ETH with max_rr=2.0:')
print(f'  Ann={m.get("ann_pct")}, DD={m.get("dd_pct")}, R/DD={m.get("r_dd")}')