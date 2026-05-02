import run_v5
import copy

# Try trail + atr combo for ETH
for trail in [0.10, 0.12, 0.13, 0.14]:
    for atr in [35.0, 36.0, 37.0, 38.0]:
        cfg = run_v5.load_config('ETH')
        cfg['exit_rules']['trailing_step'] = trail
        cfg['exit_rules']['atr_sl_multiplier'] = atr
        m = run_v5.run_coin('ETH', verbose=False, cfg=cfg)
        ok = 'OK' if m['dd_pct'] <= 5.0 and m['r_dd'] >= 16.1 and m['max_cl'] <= 3 else 'FAIL'
        print('trail={}, atr={}: WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, CL={}, DD={:.1f}%, R/DD={:.1f} [{}]'.format(trail, atr, m["wr"]*100, m["ann_pct"], m["pf"], m["max_cl"], m["dd_pct"], m["r_dd"], ok))