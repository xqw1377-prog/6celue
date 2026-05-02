import run_v5
import copy

results = []
cfg = run_v5.load_config('XMR')

for cd in [20, 25, 30, 35, 40]:
    c = copy.deepcopy(cfg)
    c['exit_rules']['cooldown_bars'] = cd
    m = run_v5.run_coin('XMR', verbose=False, cfg=c)
    r = 'cd={}: CL={}, WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, DD={:.1f}%'.format(cd, m['max_cl'], m["wr"]*100, m["ann_pct"], m["pf"], m["dd_pct"])
    results.append(r)

with open('outputs/xmr_results.txt', 'w') as f:
    f.write('\n'.join(results))
print('done')