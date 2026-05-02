import re

with open('C:/Users/xqw13/6celue_v5/logs/trading_system.log', 'r', encoding='utf-8') as f:
    lines = f.readlines()

# 用户提供的开仓时间对应的symbol和时间
trades = [
    ("ZECUSDT", "04/19/2026 09:18:02"),
    ("BNBUSDT", "04/19/2026 10:27:07"),
    ("ETHUSDT", "04/19/2026 10:18:08"),
    ("TAOUSDT", "04/19/2026 10:09:11"),
    ("SOLUSDT", "04/19/2026 10:18:03"),
    ("DOTUSDT", "04/19/2026 10:15:07"),
    ("AVAXUSDT", "04/19/2026 07:45:05"),
    ("SOLUSDT", "04/19/2026 09:57:00"),
    ("BNBUSDT", "04/19/2026 09:21:16"),
    ("XRPUSDT", "04/19/2026 09:54:39"),
]

print("="*70)
print("检查是否真的是S级开单")
print("="*70)

# 找开仓前后的GRM approved记录
for sym, open_time in trades:
    print(f"\n--- {sym} 开仓时间: {open_time} ---")
    
    # 找到这个symbol的GRM approved记录
    found = False
    for i, line in enumerate(lines):
        if f'{sym}' in line and '[GRM]' in line and 'approved:' in line:
            # 检查时间接近
            if '2026-04-19' in line:
                match = re.search(r'2026-04-19 (\d{2}:\d{2}:\d{2}).*GRM approved: notional=([0-9]+) lev=([0-9]+).*omega=([0-9.]+) tier=([A-Z])', line)
                if match:
                    time = match.group(1)
                    notional = match.group(2)
                    lev = match.group(3)
                    omega = match.group(4)
                    tier = match.group(5)
                    
                    # 检查是否是大单 (notional >= 8000)
                    if int(notional) >= 8000:
                        print(f"  ✅ S级大单: notional=${notional} omega={omega} lev={lev}x tier={tier}")
                        found = True
                    elif tier == 'S':
                        print(f"  ✅ S级: notional=${notional} omega={omega} lev={lev}x tier={tier}")
                        found = True
    
    if not found:
        # 尝试找最近的GRM记录
        print(f"  未找到S级记录，查找其他级别...")
        for i, line in enumerate(lines):
            if f'{sym}' in line and '[GRM]' in line and 'approved:' in line:
                if '2026-04-19' in line:
                    match = re.search(r'2026-04-19 (\d{2}:\d{2}:\d{2}).*GRM approved: notional=([0-9]+) lev=([0-9]+).*omega=([0-9.]+) tier=([A-Z])', line)
                    if match:
                        time = match.group(1)
                        notional = match.group(2)
                        lev = match.group(3)
                        omega = match.group(4)
                        tier = match.group(5)
                        print(f"  找到: notional=${notional} omega={omega} lev={lev}x tier={tier}")
                        break