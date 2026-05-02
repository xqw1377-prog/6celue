from analysis.live_vs_offline_agent import run_diagnosis
import json
from datetime import datetime

print("=" * 60)
print("离线对照复盘 · 批量诊断")
print("=" * 60)

coins_batch1 = ["ADAUSDT", "DOGEUSDT", "SUIUSDT", "LTCUSDT"]
coins_batch2 = ["XRPUSDT", "WLDUSDT"]
all_coins = coins_batch1 + coins_batch2

results = {}

for batch_name, coins in [("BATCH-1", coins_batch1), ("BATCH-2", coins_batch2)]:
    print(f"\n>>> {batch_name}: {coins}")
    report = run_diagnosis(
        symbols=coins,
        days=3,
        lookback_hours=24,
        skip_sync=True,
    )
    for p in report.per_symbol:
        off = p.offline
        live = p.live
        live_wr = (live.pure_v5_wins / live.pure_v5_trades * 100) if live.pure_v5_trades else 0
        off_wr = (off.win_rate * 100) if off and off.trades_count > 0 else 0
        off_n = off.trades_count if off else 0
        results[p.symbol] = {
            "severity": p.severity,
            "live_trades": live.trades_count,
            "live_wr_pct": round(live_wr, 1),
            "offline_trades": off_n,
            "offline_wr_pct": round(off_wr, 1),
            "offline_pf": round(off.profit_factor, 2) if off and off.trades_count > 0 else None,
            "offline_ann_pct": round(off.ann_pct, 1) if off and off.trades_count > 0 else None,
            "offline_dd_pct": round(off.dd_pct, 1) if off and off.trades_count > 0 else None,
            "findings": p.findings[:3],
        }
        gap = off_wr - live_wr
        gap_str = f"{gap:+.1f}pp" if off_n > 0 else "N/A"
        print(f"  {p.symbol:12s} | severity={p.severity:8s} | live={live.trades_count}tr({live_wr:.0f}%) | "
              f"offline={off_n}tr({off_wr:.0f}%) | gap={gap_str} | pf={results[p.symbol]['offline_pf']} | ann={results[p.symbol]['offline_ann_pct']}%")

print("\n" + "=" * 60)
print("汇总")
print("=" * 60)
for sym, r in results.items():
    print(f"{sym}: live_wr={r['live_wr_pct']}% / offline_wr={r['offline_wr_pct']}% | {r['findings'][0] if r['findings'] else 'OK'}")

ts = datetime.now().strftime("%Y%m%d_%H%M%S")
out_path = f"outputs/offline_diag_{ts}.json"
import os
os.makedirs("outputs", exist_ok=True)
with open(out_path, "w", encoding="utf-8") as f:
    json.dump(results, f, indent=2, ensure_ascii=False)
print(f"\n结果已保存: {out_path}")