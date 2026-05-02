import run_v5
import copy

print('BNB fixes (WR=74.61->75.70, CL=6->4, DD=8.4->6.70):', flush=True)
cfg = run_v5.load_config('BNB')
for atr in [20.0, 25.0, 30.0, 35.0]:
    c = copy.deepcopy(cfg)
    c['exit_rules']['atr_sl_multiplier'] = atr
    m = run_v5.run_coin('BNB', verbose=False, cfg=c)
    ok = 'OK' if m['dd_pct'] <= 6.70 and m["wr"]*100 >= 75.70 and m['max_cl'] <= 4 else 'FAIL'
    print('atr={}: CL={}, WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, DD={:.1f}%, R/DD={:.1f} [{}]'.format(atr, m['max_cl'], m["wr"]*100, m["ann_pct"], m["pf"], m["dd_pct"], m["r_dd"], ok), flush=True)

print()
print('BCH fixes (WR=73.45->75.38, DD=10.5->9.00):', flush=True)
cfg = run_v5.load_config('BCH')
for atr in [20.0, 25.0, 30.0, 35.0]:
    c = copy.deepcopy(cfg)
    c['exit_rules']['atr_sl_multiplier'] = atr
    m = run_v5.run_coin('BCH', verbose=False, cfg=c)
    ok = 'OK' if m['dd_pct'] <= 9.00 and m["wr"]*100 >= 75.38 and m['max_cl'] <= 4 else 'FAIL'
    print('atr={}: CL={}, WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, DD={:.1f}%, R/DD={:.1f} [{}]'.format(atr, m['max_cl'], m["wr"]*100, m["ann_pct"], m["pf"], m["dd_pct"], m["r_dd"], ok), flush=True)

print('done', flush=True)