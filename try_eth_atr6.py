import run_v5
import copy

for atr in [49.0, 50.0, 51.0, 53.0, 55.0]:
    cfg = run_v5.load_config('ETH')
    cfg['exit_rules']['atr_sl_multiplier'] = atr
    m = run_v5.run_coin('ETH', verbose=False, cfg=cfg)
    print('atr={}: WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, CL={}, DD={:.1f}%, R/DD={:.1f}'.format(atr, m["wr"]*100, m["ann_pct"], m["pf"], m["max_cl"], m["dd_pct"], m["r_dd"]))