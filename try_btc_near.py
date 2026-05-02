import run_v5
import copy

print('=== BTC (WR 73.78 -> 75.71) ===')
cfg = run_v5.load_config('BTC')
for edge in [0.0040, 0.0045, 0.0050, 0.0055]:
    c = copy.deepcopy(cfg)
    c['signal']['edge_threshold'] = edge
    m = run_v5.run_coin('BTC', verbose=False, cfg=c)
    print('edge={}: CL={}, WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, DD={:.1f}%'.format(edge, m['max_cl'], m["wr"]*100, m["ann_pct"], m["pf"], m["dd_pct"]))

print()
print('=== NEAR (DD 6.9 -> 5.2) ===')
cfg = run_v5.load_config('NEAR')
for atr in [40.0, 45.0, 50.0]:
    for trail in [0.18, 0.20, 0.22]:
        c = copy.deepcopy(cfg)
        c['exit_rules']['atr_sl_multiplier'] = atr
        c['exit_rules']['trailing_step'] = trail
        m = run_v5.run_coin('NEAR', verbose=False, cfg=c)
        ok = 'OK' if m['dd_pct'] <= 5.2 else 'FAIL'
        print('atr={}, trail={}: CL={}, WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, DD={:.1f}%, R/DD={:.1f} [{}]'.format(atr, trail, m['max_cl'], m["wr"]*100, m["ann_pct"], m["pf"], m["dd_pct"], m["r_dd"], ok))