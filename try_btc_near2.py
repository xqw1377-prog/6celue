import run_v5
import copy

results = []

print('=== BTC (WR 73.78 -> 75.71) ===', flush=True)
cfg = run_v5.load_config('BTC')
for edge in [0.0040, 0.0045, 0.0050, 0.0055]:
    c = copy.deepcopy(cfg)
    c['signal']['edge_threshold'] = edge
    m = run_v5.run_coin('BTC', verbose=False, cfg=c)
    r = 'edge={}: CL={}, WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, DD={:.1f}%'.format(edge, m['max_cl'], m["wr"]*100, m["ann_pct"], m["pf"], m["dd_pct"])
    results.append(r)
    print(r, flush=True)

print('done', flush=True)
with open('outputs/btc_near_results.txt', 'w') as f:
    f.write('\n'.join(results))