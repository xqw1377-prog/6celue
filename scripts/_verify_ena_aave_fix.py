import sys
sys.path.insert(0, '.')
import run_v5

print('=== AAVE (修复后) ===')
m = run_v5.run_coin('AAVE', verbose=False)
print(f"  WR={m['wr']*100:.2f}%, PF={m['pf']:.2f}, CL={m['max_cl']}, DD={m['dd_pct']:.1f}%, Ann={m['ann_pct']:.1f}%, R/DD={m['r_dd']:.1f}")

print('\n=== ENA (修复后) ===')
m = run_v5.run_coin('ENA', verbose=False)
print(f"  WR={m['wr']*100:.2f}%, PF={m['pf']:.2f}, CL={m['max_cl']}, DD={m['dd_pct']:.1f}%, Ann={m['ann_pct']:.1f}%, R/DD={m['r_dd']:.1f}")

print('\n=== 目标对比 ===')
print('AAVE 目标: WR=76.53%, PF=10.68, CL=5, DD=5.7%, Ann=384.5%, R/DD=67.3')
print('ENA 目标:  WR=73.99%, PF=17.32, CL=4, DD=5.2%, Ann=632.4%, R/DD=120.3')
