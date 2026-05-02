import run_v5
import copy

# AVAX needs WR 77.66, currently 75.09
print('AVAX experiments:')
cfg = run_v5.load_config('AVAX')

# Baseline
m = run_v5.run_coin('AVAX', verbose=False, cfg=cfg)
print(f'baseline: WR={m["wr"]*100:.2f}%, Ann={m["ann_pct"]:.1f}%, PF={m["pf"]:.2f}, CL={m["max_cl"]}, DD={m["dd_pct"]:.1f}%')

# Tighter omega
for oh in [10.0, 8.0]:
    c = copy.deepcopy(cfg)
    c['signal']['omega_range'][1] = oh
    m = run_v5.run_coin('AVAX', verbose=False, cfg=c)
    print(f'omega_high={oh}: WR={m["wr"]*100:.2f}%, Ann={m["ann_pct"]:.1f}%, PF={m["pf"]:.2f}, CL={m["max_cl"]}')

# Higher edge
for edge in [0.0050, 0.0060]:
    c = copy.deepcopy(cfg)
    c['signal']['edge_threshold'] = edge
    m = run_v5.run_coin('AVAX', verbose=False, cfg=c)
    print(f'edge={edge}: WR={m["wr"]*100:.2f}%, Ann={m["ann_pct"]:.1f}%, PF={m["pf"]:.2f}, CL={m["max_cl"]}')