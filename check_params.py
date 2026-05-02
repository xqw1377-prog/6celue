import run_v5

# Quick check current parameters for near-pass coins
coins = ['ETH', 'FET', 'AVAX']

for coin in coins:
    cfg = run_v5.load_config(coin)
    sig = cfg.get('signal', {})
    ex = cfg.get('exit_rules', {})
    
    print(f'{coin}:')
    print(f'  omega_range: {sig.get("omega_range")}')
    print(f'  edge_threshold: {sig.get("edge_threshold")}')
    print(f'  volume_ratio_max: {sig.get("volume_ratio_max")}')
    print(f'  max_rr: {ex.get("max_rr")}')
    print(f'  trailing_step: {ex.get("trailing_step")}')
    print(f'  cooldown_bars: {ex.get("cooldown_bars")}')
    print()