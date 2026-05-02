import run_v5
import copy

def test(cfg, coin):
    m = run_v5.run_coin(coin, verbose=False, cfg=cfg)
    if m:
        print(f'  WR={m["wr"]*100:.2f}%, PF={m["pf"]:.2f}, Ann={m["ann_pct"]:.1f}%, DD={m["dd_pct"]:.1f}%, R/DD={m["r_dd"]:.1f}, CL={m["max_cl"]}')

print('=== FET (need ann 397.6) ===')
cfg = run_v5.load_config('FET')
print('current:')
test(cfg, 'FET')

# Try higher max_rr
for rr in [8.0, 10.0]:
    c = copy.deepcopy(cfg)
    c['exit_rules']['max_rr'] = rr
    print(f'max_rr={rr}:')
    test(c, 'FET')

print()
print('=== AVAX (need WR 77.66) ===')
cfg = run_v5.load_config('AVAX')
print('current:')
test(cfg, 'AVAX')

# Try tighter omega
for oh in [10.0, 8.0, 6.0]:
    c = copy.deepcopy(cfg)
    c['signal']['omega_range'][1] = oh
    print(f'omega_high={oh}:')
    test(c, 'AVAX')

for ol in [1.2, 1.5, 2.0]:
    c = copy.deepcopy(cfg)
    c['signal']['omega_range'][0] = ol
    print(f'omega_low={ol}:')
    test(c, 'AVAX')