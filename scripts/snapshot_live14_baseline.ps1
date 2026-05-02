$ErrorActionPreference = 'Stop'

$stamp = (Get-Date -Format 'yyyyMMdd_HHmmss')

$env:VPE_DECISION_ENABLE = "1"
$env:VPE_DYNAMIC_THRESH_ENABLE = "1"
$env:VPE_DYNAMIC_TREND_PCTL = "90"
$env:VPE_VACUUM_ENABLE = "0"
$env:VPE_RECHECK_ENABLE = "0"

$env:BASELINE_OUT_JSON = "docs/baselines/live14_baseline_$stamp.json"
$env:BASELINE_OUT_MD = "docs/baselines/live14_baseline_$stamp.md"

python -u -B scripts/generate_live14_baseline.py

$env:BASELINE_PATH = $env:BASELINE_OUT_JSON
$env:OUT_MD = "docs/baselines/live14_drift_vs_original_$stamp.md"
python -B scripts/report_live14_drift_vs_original.py

Write-Host "Done: $env:BASELINE_OUT_JSON"

