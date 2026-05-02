import run_v5
import copy

print('BTC omega adjustments:', flush=True)
cfg = run_v5.load_config('BTC')
for ol in [1.2, 1.5, 2.0]:
    for oh in [8.0, 10.0, 15.0]:
        c = copy.deepcopy(cfg)
        c['signal']['omega_range'] = [ol, oh]
        m = run_v5.run_coin('BTC', verbose=False, cfg=c)
        print('ol={}, oh={}: CL={}, WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, DD={:.1f}%'.format(ol, oh, m['max_cl'], m["wr"]*100, m["ann_pct"], m["pf"], m["dd_pct"]), flush=True)

print('done', flush=True)