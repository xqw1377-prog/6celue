import re

with open('C:/Users/xqw13/6celue_v5/logs/trading_system.log', 'r', encoding='utf-8') as f:
    lines = f.readlines()

print("="*70)
print("4月19日 开仓事件 - GRM tier分布检查")
print("="*70)

# 收集所有4月19日的GRM批准记录
grm_approved = []
for line in lines:
    if '2026-04-19' in line and '[GRM]' in line and 'approved:' in line:
        match = re.search(r'\[GRM\] ([A-Z]+USDT) approved: notional=([0-9]+) lev=([0-9]+) margin=([0-9.]+) \| omega=([0-9.]+) tier=([A-Z])', line)
        if match:
            sym = match.group(1)
            notional = int(match.group(2))
            lev = int(match.group(3))
            margin = float(match.group(4))
            omega = float(match.group(5))
            tier = match.group(6)
            
            grm_approved.append({
                'sym': sym,
                'notional': notional,
                'lev': lev,
                'omega': omega,
                'tier': tier,
                'line': line.strip()
            })

print(f"\n总共 GRM approved 次数: {len(grm_approved)}\n")

# 按tier分类
tier_s = [r for r in grm_approved if r['tier'] == 'S']
tier_a = [r for r in grm_approved if r['tier'] == 'A']
tier_b = [r for r in grm_approved if r['tier'] == 'B']

print(f"S级开仓: {len(tier_s)} 次")
print(f"A级开仓: {len(tier_a)} 次") 
print(f"B级开仓: {len(tier_b)} 次")

# 检查大单 (notional >= 8000)
print("\n" + "="*70)
print("大单 (notional >= $8000):")
print("-"*70)

large_s = [r for r in tier_s if r['notional'] >= 8000]
large_a = [r for r in tier_a if r['notional'] >= 8000]
large_b = [r for r in tier_b if r['notional'] >= 8000]

print(f"S级大单: {len(large_s)}")
print(f"A级大单: {len(large_a)}")
print(f"B级大单: {len(large_b)}")

# 显示所有S级大单
print("\n--- S级大单详情 (高omega高仓位) ---")
for r in large_s:
    print(f"  {r['sym']}: notional=${r['notional']} omega={r['omega']:.2f} lev={r['lev']}x")

# 检查高omega交易的方向
print("\n" + "="*70)
print("高Omega开仓 (omega >= 3.0):")
print("-"*70)

high_omega = [r for r in grm_approved if r['omega'] >= 3.0]
print(f"高omega交易数量: {len(high_omega)}")

# 检查这些交易的最终结果 - 需要看平仓日志
print("\n--- 检查高omega交易的平仓结果 ---")

# 获取开仓的高omega交易symbol
high_omega_symbols = set(r['sym'] for r in high_omega)

# 查找这些交易是否平仓了
closed = []
for line in lines:
    if '2026-04-19' in line and 'LIVE: Closing position' in line:
        for sym in high_omega_symbols:
            if f'{sym}' in line:
                # 提取平仓原因和pnl
                match = re.search(r'Closing position.*reason=(\w+).*pnl_r=([0-9.\-]+)', line)
                if match:
                    reason = match.group(1)
                    pnl = float(match.group(2))
                    closed.append((sym, reason, pnl))

# 统计结果
win_count = sum(1 for x in closed if x[2] > 0)
loss_count = sum(1 for x in closed if x[2] < 0)
print(f"已平仓: {len(closed)} 笔")
print(f"盈利: {win_count} 笔")
print(f"亏损: {loss_count} 笔")

print("\n--- 亏损交易详情 ---")
for sym, reason, pnl in closed:
    if pnl < 0:
        print(f"  {sym}: {reason} pnl_r={pnl:.2f}")

print("\n" + "="*70)
print("关键发现:")
print("-"*70)
print(f"1. 4月19日共批准 {len(grm_approved)} 笔交易")
print(f"2. S级(高omega) {len(tier_s)} 笔, 其中大单 {len(large_s)} 笔")
print(f"3. 如果S级大单全部亏损，需要调查原因")

# 检查具体币种的omega和方向关系
print("\n--- 检查具体币种的omega与方向 ---")
# 需要结合开仓方向
opens = {}
for line in lines:
    if '2026-04-19' in line and 'LIVE: Opening' in line:
        match = re.search(r'\[([A-Z]+USDT)\].*LIVE: Opening (BUY|SELL)', line)
        if match:
            sym = match.group(1)
            direction = match.group(2)
            opens[sym] = direction

# 显示S级大单的方向
for r in large_s:
    sym = r['sym']
    direction = opens.get(sym, '?')
    print(f"  {sym}: omega={r['omega']:.2f} -> {direction}")