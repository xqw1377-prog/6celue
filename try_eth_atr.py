import run_v5
import copy

for atr in [38.0, 40.0, 45.0, 50.0]:
    cfg = run_v5.load_config('ETH')
    cfg['exit_rules']['atr_sl_multiplier'] = atr
    m = run_v5.run_coin('ETH', verbose=False, cfg=cfg)
    print(f'atr={atr}: WR={m["wr"]*100:.2f}%, Ann={m["ann_pct"]:.1f}%, PF={m["pf"]:.2f}, CL={m["max_cl"]}, DD={m["dd_pct"]:.1f}%, R/DD={m["r_dd"]:.1f}')