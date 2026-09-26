$ErrorActionPreference = "Stop"

$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONUNBUFFERED = "1"
$env:V5_DIAGNOSTICS_LOG_DISABLE = "1"
$env:VPE_RECHECK_ENABLE = "0"
$env:VPE_VACUUM_ENABLE = "0"
$env:VPE_DECISION_ENABLE = "1"
$env:VPE_DYNAMIC_THRESH_ENABLE = "1"
$env:VPE_DYNAMIC_TREND_PCTL = "90"

python -u -B scripts/sync_backtest_data_daily.py --interval 3m --years 4 --min-fresh-hours 6
python -u -B scripts/gate_run24_vs_original_frozen.py
python -u -B scripts/generate_run24_baseline.py

$end = (Get-Date).ToUniversalTime().Date
$start = $end.AddDays(-7)
python -u -B scripts/build_v8_strategy_library_run24.py --start $start.ToString("yyyy-MM-dd") --end $end.ToString("yyyy-MM-dd") --out-dir outputs/run24_last7d_daily

$latest = Get-ChildItem docs/baselines/run24_baseline_*.json | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $latest) {
  throw "No run24_baseline_*.json found under docs/baselines"
}
python -u -B scripts/report_run24_vs_original.py --baseline $latest.FullName
