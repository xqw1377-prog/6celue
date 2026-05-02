import run_v5
import copy

# XMR: CL=5 need <=4
print('=== XMR (CL 5->4) ===')
cfg = run_v5.load_config('XMR')
print('baseline: CL={}, WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, DD={:.1f}%'.format(
    run_v5.run_coin('XMR', verbose=False, cfg=cfg)['max_cl'],
    run_v5.run_coin('XMR', verbose=False, cfg=cfg)['wr']*100,
    run_v5.run_coin('XMR', verbose=False, cfg=cfg)['ann_pct'],
    run_v5.run_coin('XMR', verbose=False, cfg=cfg)['pf'],
    run_v5.run_coin('XMR', verbose=False, cfg=cfg)['dd_pct']))

for cd in [20, 25, 30, 35, 40]:
    c = copy.deepcopy(cfg)
    c['exit_rules']['cooldown_bars'] = cd
    m = run_v5.run_coin('XMR', verbose=False, cfg=c)
    print('cd={}: CL={}, WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, DD={:.1f}%'.format(cd, m['max_cl'], m["wr"]*100, m["ann_pct"], m["pf"], m["dd_pct"]))