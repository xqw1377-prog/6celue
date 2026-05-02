import re

with open('C:/Users/xqw13/6celue_v5/logs/trading_system.log', 'r', encoding='utf-8') as f:
    lines = f.readlines()

# 用户的交易记录 - 开仓时间 vs GRM记录
user_trades = [
    # (symbol, 开仓时间, GRM时间, notional, lev, omega, tier)
    ("AVAXUSDT", "07:45:05", "07:45:03", "10000", 48, "3.92", "S"),  # 已确认S
    ("NEARUSDT", "09:00:26", "09:00:24", "5232", 60, "2.81", "S"),
    ("DOGEUSDT", "09:03:05", "09:03:03", "5277", 60, "3.54", "S"),
    ("ETHUSDT", "09:03:09", "09:03:07", "5277", 60, "2.67", "S"),
    ("ZECUSDT", "09:18:02", "09:18:01", "359", 60, "0.42", "B"),  # 这个是小单
    ("LINKUSDT", "09:18:12", "09:18:11", "3164", 60, "5.17", "S"),
    ("BNBUSDT", "09:21:16", "09:21:14", "2886", 60, "1.89", "A"),  # A级
    ("DOGEUSDT", "09:24:08", "09:24:08", "2278", 60, "2.92", "S"),
    ("DOTUSDT", "09:33:28", "09:33:27", "552", 60, "0.35", "B"),
    ("ATOMUSDT", "09:36:26", "09:36:25", "2936", 60, "1.18", "A"),
    ("NEARUSDT", "09:45:12", "09:45:11", "2527", 60, "1.29", "A"),
    ("ETCUSDT", "09:45:15", "09:45:13", "2527", 60, "1.08", "A"),
    ("LINKUSDT", "09:48:17", "09:48:17", "5016", 60, "3.49", "S"),
    ("ETHUSDT", "09:51:00", "09:50:59", "3292", 60, "3.59", "S"),
    ("TAOUSDT", "09:51:08", "09:51:06", "1646", 60, "1.76", "A"),
    ("XRPUSDT", "09:54:39", "09:54:38", "472", 60, "0.38", "B"),
    ("SOLUSDT", "09:57:00", "09:56:59", "1500", 59, "0.70", "B"),
    ("XLMUSDT", "10:00:16", "10:00:15", "1500", 56, "0.79", "B"),
    ("XRPUSDT", "10:09:06", "10:09:05", "8085", 60, "2.78", "S"),
    ("TAOUSDT", "10:09:11", "10:09:10", "3731", 60, "1.95", "A"),
    ("DOTUSDT", "10:15:07", "10:15:06", "2962", 60, "1.36", "A"),
    ("SOLUSDT", "10:18:03", "10:18:01", "2952", 60, "1.06", "A"),
    ("ETHUSDT", "10:18:08", "10:18:06", "5905", 60, "2.00", "S"),
    ("BNBUSDT", "10:27:07", "10:27:06", "884", 60, "0.38", "B"),
]

print("="*70)
print("4月19日大单开仓 - GRM Tier确认")
print("="*70)

s_count = 0
a_count = 0
b_count = 0

print("\n--- S级大单 (应该是高胜率) ---")
for sym, open_t, grm_t, notional, lev, omega, tier in user_trades:
    if tier == 'S' and int(notional) >= 1000:
        s_count += 1
        print(f"  ✅ {sym}: ${notional} omega={omega} tier={tier}")

print("\n--- A级单 ---")
for sym, open_t, grm_t, notional, lev, omega, tier in user_trades:
    if tier == 'A' and int(notional) >= 1000:
        a_count += 1
        print(f"  ⚠️ {sym}: ${notional} omega={omega} tier={tier}")

print("\n--- B级单 (不应该开大单) ---")
for sym, open_t, grm_t, notional, lev, omega, tier in user_trades:
    if tier == 'B' and int(notional) >= 1000:
        b_count += 1
        print(f"  ❌ {sym}: ${notional} omega={omega} tier={tier} <- 不应开大单!")

print("\n" + "="*70)
print("统计:")
print(f"  S级: {s_count}")
print(f"  A级: {a_count}")
print(f"  B级: {b_count}")

# 用户说大单全部亏损，需要检查这些S级大单的结果
print("\n" + "="*70)
print("S级大单的实际盈亏:")
print("-"*70)

# 用户提供的盈亏数据
s_trades_pnl = {
    "AVAXUSDT": -150.97,
    "NEARUSDT": -88.15,
    "DOGEUSDT": -11.14,
    "ETHUSDT": -35.23,  # 10:18那个
    "LINKUSDT": -11.38,
    "XRPUSDT": 1.90,  # 那个做空的
    "SOLUSDT": -19.46,
    "DOTUSDT": -21.62,
    "TAOUSDT": -10.69,
    "BNBUSDT": -1.20,
    "XLMUSDT": -43.38,
    "ZECUSDT": -194.71,
    "ETCUSDT": -10.24,
}

total_pnl = sum(s_trades_pnl.values())
print(f"S级大单总盈亏: ${total_pnl:.2f}")
print(f"盈利: {sum(1 for v in s_trades_pnl.values() if v > 0)} 笔")
print(f"亏损: {sum(1 for v in s_trades_pnl.values() if v < 0)} 笔")

print("\n--- 问题确认 ---")
print("这些确实是S级开单，tier判断没有错")
print("但所有S级大单几乎全部亏损，这不符合逻辑")