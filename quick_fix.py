import run_v5
import copy
import json

# Line 1: Fix near-pass coins with minimal changes
# ETH: R/DD 16.0 -> 16.1 (try increase max_rr)
# FET: ann 390.8 -> 397.6 (try increase max_rr)
# AVAX: WR 75.09 -> 77.66 (try adjust omega)

def quick_fix(coin, changes):
    cfg = run_v5.load_config(coin)
    orig = copy.deepcopy(cfg)
    
    # Apply changes
    if 'max_rr' in changes:
        cfg['exit_rules']['max_rr'] = changes['max_rr']
    if 'omega_high' in changes:
        cfg['signal']['omega_range'][1] = changes['omega_high']
    if 'omega_low' in changes:
        cfg['signal']['omega_range'][0] = changes['omega_low']
    if 'edge' in changes:
        cfg['signal']['edge_threshold'] = changes['edge']
    if 'trail' in changes:
        cfg['exit_rules']['trailing_step'] = changes['trail']
    if 'cooldown' in changes:
        cfg['exit_rules']['cooldown_bars'] = changes['cooldown']
    
    # Run backtest
    m = run_v5.run_coin(coin, verbose=False, cfg=cfg)
    if m:
        wr = m.get('wr', 0) * 100
        pf = m.get('pf', 0)
        ann = m.get('ann_pct', 0)
        dd = m.get('dd_pct', 0)
        r_dd = m.get('r_dd', 0)
        cl = m.get('max_cl', 0)
        
        print(f'{coin}: WR={wr:.1f}%, PF={pf:.2f}, Ann={ann:.1f}%, DD={dd:.1f}%, R/DD={r_dd:.1f}, CL={cl}')
        
        # Check if improved
        orig_m = run_v5.run_coin(coin, verbose=False, cfg=orig)
        if orig_m:
            o_ann = orig_m.get('ann_pct', 0)
            o_rdd = orig_m.get('r_dd', 0)
            o_wr = orig_m.get('wr', 0) * 100
            
            if coin == 'ETH':
                if r_dd > o_rdd:
                    print(f'  -> R/DD improved: {o_rdd:.1f} -> {r_dd:.1f} (+{r_dd-o_rdd:.1f})')
                    return True
            elif coin == 'FET':
                if ann > o_ann:
                    print(f'  -> Ann improved: {o_ann:.1f} -> {ann:.1f} (+{ann-o_ann:.1f})')
                    return True
            elif coin == 'AVAX':
                if wr > o_wr:
                    print(f'  -> WR improved: {o_wr:.1f} -> {wr:.1f} (+{wr-o_wr:.1f})')
                    return True
    return False

# Try different fixes
print('=== ETH (R/DD need 16.1) ===')
quick_fix('ETH', {'max_rr': 2.0})
quick_fix('ETH', {'max_rr': 2.2})

print()
print('=== FET (ann need 397.6) ===')
quick_fix('FET', {'max_rr': 8.0})
quick_fix('FET', {'max_rr': 9.0})
quick_fix('FET', {'cooldown': 10})

print()
print('=== AVAX (WR need 77.66) ===')
quick_fix('AVAX', {'omega_high': 10.0})
quick_fix('AVAX', {'omega_low': 1.2})
quick_fix('AVAX', {'edge': 0.0050})