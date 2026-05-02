import run_v5

# Get baseline for FET
m = run_v5.run_coin('FET', verbose=False)
print(f'FET baseline: Ann={m["ann_pct"]:.1f}%, WR={m["wr"]*100:.2f}%, PF={m["pf"]:.2f}, CL={m["max_cl"]}, DD={m["dd_pct"]:.1f}%, R/DD={m["r_dd"]:.1f}')

# Also check what's causing CL=4 (hard limit)
cfg = run_v5.load_config('FET')
print(f'Cooldown bars: {cfg["exit_rules"]["cooldown_bars"]}')

# Try lower cooldown
c = run_v5.load_config('FET')
c['exit_rules']['cooldown_bars'] = 10
m2 = run_v5.run_coin('FET', verbose=False, cfg=c)
print(f'FET cooldown=10: Ann={m2["ann_pct"]:.1f}%, WR={m2["wr"]*100:.2f}%, PF={m2["pf"]:.2f}, CL={m2["max_cl"]}, DD={m2["dd_pct"]:.1f}%, R/DD={m2["r_dd"]:.1f}')

c['exit_rules']['cooldown_bars'] = 5
m3 = run_v5.run_coin('FET', verbose=False, cfg=c)
print(f'FET cooldown=5: Ann={m3["ann_pct"]:.1f}%, WR={m3["wr"]*100:.2f}%, PF={m3["pf"]:.2f}, CL={m3["max_cl"]}, DD={m3["dd_pct"]:.1f}%, R/DD={m3["r_dd"]:.1f}')