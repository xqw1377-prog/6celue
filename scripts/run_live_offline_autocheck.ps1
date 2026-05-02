param(
    [string]$WindowStartUtc = "",
    [string]$WindowEndUtc = "",
    [string]$Symbols = "AAVEUSDT,ADAUSDT,BTCUSDT,DOGEUSDT,ENAUSDT,ETHUSDT,FETUSDT,HYPEUSDT,LINKUSDT,LTCUSDT,ORDIUSDT,SOLUSDT,SUIUSDT,XMRUSDT,XRPUSDT"
)

$ErrorActionPreference = "Stop"

if (($WindowStartUtc -and -not $WindowEndUtc) -or (-not $WindowStartUtc -and $WindowEndUtc)) {
  throw "Provide both WindowStartUtc and WindowEndUtc, or neither."
}

python "scripts/rebuild_execution_audit.py" --state "state_live/state.json"

$baseArgs = @(
  "--emit-trades",
  "--strict-comparable-only",
  "--symbols", $Symbols
)
if ($WindowStartUtc -and $WindowEndUtc) {
  $baseArgs += @("--window-start-utc", $WindowStartUtc, "--window-end-utc", $WindowEndUtc)
}

python "scripts/compare_live_vs_offline_last24h.py" @baseArgs --offline-mode exec --out "docs/baselines/live_vs_offline_autocheck_exec.json"
python "scripts/compare_live_vs_offline_last24h.py" @baseArgs --offline-mode v4 --out "docs/baselines/live_vs_offline_autocheck_v4.json"
python "scripts/diff_exec_vs_replay_parity.py" --exec-report "docs/baselines/live_vs_offline_autocheck_exec.json" --replay-report "docs/baselines/live_vs_offline_autocheck_v4.json" --out "docs/baselines/live_vs_offline_autocheck_diff.json"

Write-Host "Autocheck complete:"
Write-Host "  docs/baselines/live_vs_offline_autocheck_exec.json"
Write-Host "  docs/baselines/live_vs_offline_autocheck_v4.json"
Write-Host "  docs/baselines/live_vs_offline_autocheck_diff.json"

