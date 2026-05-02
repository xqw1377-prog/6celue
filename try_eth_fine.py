import run_v5
import copy

# Try finer grid around current config (atr=35, trail=0.15)
for trail in [0.15, 0.155, 0.16, 0.165, 0.17]:
    for atr in [33.0, 34.0, 35.0, 36.0]:
        cfg = run_v5.load_config('ETH')
        cfg['exit_rules']['trailing_step'] = trail
        cfg['exit_rules']['atr_sl_multiplier'] = atr
        m = run_v5.run_coin('ETH', verbose=False, cfg=cfg)
        ok = 'OK' if m['dd_pct'] <= 5.0 and m['r_dd'] >= 16.1 and m['max_cl'] <= 3 else 'FAIL'
        print('trail={}, atr={}: WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, CL={}, DD={:.1f}%, R/DD={:.1f} [{}]'.format(trail, atr, m["wr"]*100, m["ann_pct"], m["pf"], m["max_cl"], m["dd_pct"], m["r_dd"], ok))