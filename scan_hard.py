import run_v5
import copy

# Quick scan all hard-gate coins
coins = ['XMR', 'BTC', 'BNB', 'OP', 'NEAR', 'BCH', 'TIA']

for coin in coins:
    cfg = run_v5.load_config(coin)
    m = run_v5.run_coin(coin, verbose=False, cfg=cfg)
    print('{}: WR={:.2f}%, Ann={:.1f}%, PF={:.2f}, CL={}, DD={:.1f}%, R/DD={:.1f}'.format(
        coin, m["wr"]*100, m["ann_pct"], m["pf"], m["max_cl"], m["dd_pct"], m["r_dd"]))