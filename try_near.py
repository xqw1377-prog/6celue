import run_v5
import copy

print('NEAR DD fixes:', flush=True)
cfg = run_v5.load_config('NEAR')
for atr in [35.0, 40.0, 45.0, 50.0, 55.0]:
    c = copy.deepcopy(cfg)
    c['exit_rules']['atr_sl_multiplier'] = atr
    m = run_v5.run_coin('NEAR', verbose=False, cfg=c)
    ok = 'OK' if m['dd_pct'] <= 5.2 else 'FAIL'
    print('atr={}: CL={}, WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, DD={:.1f}%, R/DD={:.1f} [{}]'.format(atr, m['max_cl'], m["wr"]*100, m["ann_pct"], m["pf"], m["dd_pct"], m["r_dd"], ok), flush=True)

print('done', flush=True)