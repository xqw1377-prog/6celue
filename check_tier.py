import re

with open('C:/Users/xqw13/6celue_v5/logs/trading_system.log', 'r', encoding='utf-8') as f:
    lines = f.readlines()

print("="*70)
print("4月19日 开仓事件 - GRM tier分布检查")
print("="*70)

# 收集所有4月19日的GRM批准记录
grm_approved = {}
for line in lines:
    if '2026-04-19' in line and '[GRM]' in line and 'approved' in line:
        match = re.search(r'\[([A-Z]+USDT)\].*approved: notional=([0-9]+) lev=([0-9]+) margin=([0-9.]+) \| omega=([0-9.]+) tier=([A-Z])', line)
        if match:
            sym = match.group(1)
            notional = int(match.group(2))
            lev = int(match.group(3))
            margin = float(match.group(4))
            omega = float(match.group(5))
            tier = match.group(6)
            
            if sym not in grm_approved:
                grm_approved[sym] = []
            grm_approved[sym].append({
                'notional': notional,
                'lev': lev,
                'omega': omega,
                'tier': tier,
                'line': line.strip()
            })

print(f"\n总共 {len(grm_approved)} 个币种有GRM批准记录\n")

# 按tier分类
tier_s = []
tier_a = []
tier_b = []

for sym, records in grm_approved.items():
    for r in records:
        if r['tier'] == 'S':
            tier_s.append((sym, r))
        elif r['tier'] == 'A':
            tier_a.append((sym, r))
        else:
            tier_b.append((sym, r))

print(f"S级开仓: {len(tier_s)} 次")
print(f"A级开仓: {len(tier_a)} 次") 
print(f"B级开仓: {len(tier_b)} 次")
print(f"总计: {len(tier_s) + len(tier_a) + len(tier_b)}")

print("\n" + "="*70)
print("S级开仓详情 (高omega, 应该是高胜率):")
print("-"*70)
for sym, r in tier_s[:20]:
    print(f"  {sym}: notional=${r['notional']} omega={r['omega']:.2f} lev={r['lev']}x")

print("\n" + "="*70)
print("A级开仓详情:")
print("-"*70)
for sym, r in tier_a[:20]:
    print(f"  {sym}: notional=${r['notional']} omega={r['omega']:.2f} lev={r['lev']}x")

# 检查大单（notional >= 10000）
print("\n" + "="*70)
print("大单 (notional >= $10000) 检查:")
print("-"*70)

large_notional = []
for sym, records in grm_approved.items():
    for r in records:
        if r['notional'] >= 10000:
            large_notional.append((sym, r))

print(f"大单数量: {len(large_notional)}")

tier_s_large = [x for x in large_notional if x[1]['tier'] == 'S']
tier_a_large = [x for x in large_notional if x[1]['tier'] == 'A']
tier_b_large = [x for x in large_notional if x[1]['tier'] == 'B']

print(f"  S级大单: {len(tier_s_large)}")
print(f"  A级大单: {len(tier_a_large)}")
print(f"  B级大单: {len(tier_b_large)}")

if tier_b_large:
    print("\n⚠️ B级大单详情 (需要调查):")
    for sym, r in tier_b_large:
        print(f"  {sym}: notional=${r['notional']} omega={r['omega']:.2f}")

print("\n" + "="*70)
print("omega 分布统计:")
print("-"*70)
all_omegas = [r['omega'] for records in grm_approved.values() for r in records]
print(f"min: {min(all_omegas):.2f}")
print(f"max: {max(all_omegas):.2f}")
print(f"avg: {sum(all_omegas)/len(all_omegas):.2f}")