from run_v5 import run_coin
coins = ['HYPE', 'ENA', 'AAVE', 'OP']
for c in coins:
    m = run_coin(c, return_metrics=True, frozen=False)
    print(f'{c}: WR={m["wr"]*100:.1f}%, PF={m["pf"]:.2f}, CL={m["max_cl"]}, DD={m["dd_pct"]:.1f}%, Ann={m["ann_pct"]:.1f}%, R/DD={m["r_dd"]:.1f}, trades={m["n_trades"]}')