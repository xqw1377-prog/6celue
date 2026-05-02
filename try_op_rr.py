import run_v5
import copy

print('OP atr=30 + max_rr fixes:', flush=True)
for rr in [1.8, 2.0, 2.2, 2.5, 3.0]:
    cfg = run_v5.load_config('OP')
    cfg['exit_rules']['atr_sl_multiplier'] = 30.0
    cfg['exit_rules']['max_rr'] = rr
    m = run_v5.run_coin('OP', verbose=False, cfg=cfg)
    ok = 'OK' if m['dd_pct'] <= 10.0 and m["wr"]*100 >= 79.60 and m['max_cl'] <= 4 else 'FAIL'
    print('rr={}: CL={}, WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, DD={:.1f}%, R/DD={:.1f} [{}]'.format(rr, m['max_cl'], m["wr"]*100, m["ann_pct"], m["pf"], m["dd_pct"], m["r_dd"], ok), flush=True)

print()
print('OP atr=35 + max_rr fixes:', flush=True)
for rr in [1.8, 2.0, 2.2, 2.5, 3.0]:
    cfg = run_v5.load_config('OP')
    cfg['exit_rules']['atr_sl_multiplier'] = 35.0
    cfg['exit_rules']['max_rr'] = rr
    m = run_v5.run_coin('OP', verbose=False, cfg=cfg)
    ok = 'OK' if m['dd_pct'] <= 10.0 and m["wr"]*100 >= 79.60 and m['max_cl'] <= 4 else 'FAIL'
    print('rr={}: CL={}, WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, DD={:.1f}%, R/DD={:.1f} [{}]'.format(rr, m['max_cl'], m["wr"]*100, m["ann_pct"], m["pf"], m["dd_pct"], m["r_dd"], ok), flush=True)

print('done', flush=True)