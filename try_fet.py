import run_v5
import copy

# Just test FET with higher max_rr
cfg = run_v5.load_config('FET')
cfg['exit_rules']['max_rr'] = 8.0

m = run_v5.run_coin('FET', verbose=False, cfg=cfg)
if m:
    print(f'FET max_rr=8.0: Ann={m["ann_pct"]:.1f}%, WR={m["wr"]*100:.2f}%, PF={m["pf"]:.2f}, CL={m["max_cl"]}, DD={m["dd_pct"]:.1f}%, R/DD={m["r_dd"]:.1f}')