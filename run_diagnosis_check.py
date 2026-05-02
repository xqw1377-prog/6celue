import sys
import os
from pathlib import Path

# 设置路径
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from analysis.live_vs_offline_agent import run_diagnosis

# 运行诊断分析
print("=" * 80)
print("RUNNING LIVE vs OFFLINE DIAGNOSIS")
print("=" * 80)

# 设置最近24小时窗口
from datetime import datetime, timedelta, timezone
import time

end_time = datetime.now(timezone.utc)
start_time = end_time - timedelta(hours=24)

start_str = start_time.strftime("%Y-%m-%d")
end_str = end_time.strftime("%Y-%m-%d")

print(f"Window: {start_str} to {end_str}")

try:
    report = run_diagnosis(
        symbols=["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "ADAUSDT"],
        days=3,
        lookback_hours=24.0,
        skip_sync=True,  # 跳过数据同步
        log_path=ROOT / "logs" / "diagnosis_check.log",
    )
    
    print("\n" + "=" * 80)
    print("DIAGNOSIS REPORT")
    print("=" * 80)
    
    print(f"\nGenerated: {datetime.fromtimestamp(report.generated_at, timezone.utc)}")
    print(f"Window: {datetime.fromtimestamp(report.window_start, timezone.utc)} - {datetime.fromtimestamp(report.window_end, timezone.utc)}")
    
    print("\n### PER-SYMBOL RESULTS ###")
    for sd in report.per_symbol:
        print(f"\n--- {sd.symbol} ---")
        print(f"Severity: {sd.severity}")
        print(f"Live trades: {sd.live.pure_v5_trades}")
        print(f"Live wins: {sd.live.pure_v5_wins}")
        
        if sd.offline:
            print(f"Offline trades: {sd.offline.trades_count}")
            print(f"Offline win_rate: {sd.offline.win_rate:.1%}")
        
        if sd.findings:
            print("Findings:")
            for f in sd.findings:
                print(f"  - {f}")
        
        if sd.human_findings:
            print("Human analysis:")
            for h in sd.human_findings:
                print(f"  - {h}")
    
    print("\n### GLOBAL FINDINGS ###")
    for g in report.global_findings:
        print(f"  - {g}")
    
    print("\n### TOP CAUSES ###")
    for c in report.top_causes:
        print(f"  - {c}")
    
    print("\n### RECOMMENDATIONS ###")
    for r in report.recommendations:
        print(f"  - {r}")
    
    print("\n### SUMMARY ###")
    for h in report.human_summary:
        print(f"  - {h}")

except Exception as e:
    print(f"Error: {e}")
    import traceback
    traceback.print_exc()