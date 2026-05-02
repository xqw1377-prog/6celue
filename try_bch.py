import run_v5
import copy

print('BCH atr=30 + cooldown:', flush=True)
cfg = run_v5.load_config('BCH')
for cd in [20, 25, 30, 35, 40]:
    c = copy.deepcopy(cfg)
    c['exit_rules']['atr_sl_multiplier'] = 30.0
    c['exit_rules']['cooldown_bars'] = cd
    m = run_v5.run_coin('BCH', verbose=False, cfg=c)
    ok = 'OK' if m['dd_pct'] <= 9.00 and m["wr"]*100 >= 75.38 and m['max_cl'] <= 4 else 'FAIL'
    print('cd={}: CL={}, WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, DD={:.1f}%, R/DD={:.1f} [{}]'.format(cd, m['max_cl'], m["wr"]*100, m["ann_pct"], m["pf"], m["dd_pct"], m["r_dd"], ok), flush=True)

print('done', flush=True)