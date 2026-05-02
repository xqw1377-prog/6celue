import run_v5
import copy

print('OP DD fixes (DD=15.4 -> 10.0):', flush=True)
cfg = run_v5.load_config('OP')
for atr in [15.0, 20.0, 25.0, 30.0, 35.0]:
    c = copy.deepcopy(cfg)
    c['exit_rules']['atr_sl_multiplier'] = atr
    m = run_v5.run_coin('OP', verbose=False, cfg=c)
    ok = 'OK' if m['dd_pct'] <= 10.0 else 'FAIL'
    print('atr={}: CL={}, WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, DD={:.1f}% [{}]'.format(atr, m['max_cl'], m["wr"]*100, m["ann_pct"], m["pf"], m["dd_pct"], ok), flush=True)

print()
print('TIA WR fixes (WR=79.26 -> 80.0):', flush=True)
cfg = run_v5.load_config('TIA')
for cd in [5, 10, 15, 20, 25]:
    c = copy.deepcopy(cfg)
    c['exit_rules']['cooldown_bars'] = cd
    m = run_v5.run_coin('TIA', verbose=False, cfg=c)
    ok = 'OK' if m["wr"]*100 >= 80.0 else 'FAIL'
    print('cd={}: CL={}, WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, DD={:.1f}% [{}]'.format(cd, m['max_cl'], m["wr"]*100, m["ann_pct"], m["pf"], m["dd_pct"], ok), flush=True)

print('done', flush=True)