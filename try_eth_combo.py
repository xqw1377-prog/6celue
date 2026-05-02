import run_v5
import copy

# Try ATR + max_rr combo
for atr in [48.0, 50.0, 52.0]:
    for rr in [2.0, 2.2, 2.5]:
        cfg = run_v5.load_config('ETH')
        cfg['exit_rules']['atr_sl_multiplier'] = atr
        cfg['exit_rules']['max_rr'] = rr
        m = run_v5.run_coin('ETH', verbose=False, cfg=cfg)
        ok = 'OK' if m['dd_pct'] <= 5.0 and m['r_dd'] >= 16.1 and m['max_cl'] <= 3 else 'FAIL'
        print('atr={}, rr={}: WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, CL={}, DD={:.1f}%, R/DD={:.1f} [{}]'.format(atr, rr, m["wr"]*100, m["ann_pct"], m["pf"], m["max_cl"], m["dd_pct"], m["r_dd"], ok))