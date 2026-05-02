import re

with open('C:/Users/xqw13/6celue_v5/logs/trading_system.log', 'r', encoding='utf-8') as f:
    lines = f.readlines()

print("="*70)
print("4月19日 开仓事件检查 - Omega值 vs 触发方向")
print("="*70)

# Find all opening events on 2026-04-19
opens = []
for i, line in enumerate(lines):
    if '2026-04-19' in line and 'LIVE: Opening' in line:
        # Extract symbol, direction, price, qty
        match = re.search(r'\[([A-Z]+USDT)\].*Opening (BUY|SELL).*@ ([0-9.]+)', line)
        if match:
            symbol = match.group(1)
            direction = match.group(2)
            price = match.group(3)
            # Get omega from nearby lines
            omega = "?"
            for j in range(max(0, i-10), min(len(lines), i+10)):
                if 'omega=' in lines[j] and symbol in lines[j]:
                    om = re.search(r'omega=([0-9.]+)', lines[j])
                    if om:
                        omega = om.group(1)
                        break
            opens.append((symbol, direction, price, omega, i))

print(f"\n总共开仓次数: {len(opens)}\n")

# Check direction vs omega logic
# For SELL (SHORT): omega should be low (< 1.0?) 
# For BUY (LONG): omega should be high (> 1.0?)

print("-"*70)
print(f"{'Symbol':<12} {'Direction':<8} {'Entry Price':<14} {'Omega':<8} {'Direction Correct?'}")
print("-"*70)

issues = []
for sym, direction, price, omega, idx in opens[:30]:  # Show first 30
    try:
        omega_val = float(omega) if omega != "?" else -1
        # Check: BUY should have high omega, SELL should have low omega
        # Actually in this system:
        # - BUY (LONG) = 涨, needs high omega
        # - SELL (SHORT) = 跌, needs low omega
        if direction == "BUY":
            correct = omega_val >= 1.0 if omega_val > 0 else "?"
        else:  # SELL
            correct = omega_val <= 1.5 if omega_val > 0 else "?"
        
        if correct == False:
            issues.append((sym, direction, omega))
            print(f"{sym:<12} {direction:<8} {price:<14} {omega:<8} ❌ WRONG")
        else:
            print(f"{sym:<12} {direction:<8} {price:<14} {omega:<8} ✅")
    except:
        print(f"{sym:<12} {direction:<8} {price:<14} {omega:<8} ?")

if issues:
    print("\n" + "="*70)
    print("方向与Omega不匹配的交易:")
    for sym, direction, omega in issues:
        print(f"  {sym}: {direction} @ omega={omega}")
else:
    print("\n✅ 所有开仓方向与Omega匹配")

# Check tier distribution
print("\n" + "="*70)
print("Tier 分布检查 (需要查看GRM批准的日志)")

tier_counts = {}
for i, line in enumerate(lines):
    if '2026-04-19' in line and 'GRM approved' in line:
        match = re.search(r'tier=([A-Z])', line)
        if match:
            tier = match.group(1)
            tier_counts[tier] = tier_counts.get(tier, 0) + 1

print(f"\nTier分布: {tier_counts}")
print(f"\n总计: {sum(tier_counts.values())}")