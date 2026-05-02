param(
    [double]$Hours = 24,
    [string]$WindowStartUtc = "",
    [string]$WindowEndUtc = "",
    [string]$StatePath = "",
    [double]$LinkedRateThreshold = 99.5,
    [double]$StrictLinkedRateThreshold = 100.0,
    [double]$InvalidRateThreshold = 0.0,
    [double]$InputHashMatchRateThreshold = 100.0,
    [double]$MatchLookbackSeconds = 259200,
    [switch]$SkipDataSync
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

$ts = Get-Date -Format "yyyyMMdd_HHmmss"
$outDir = Join-Path $repoRoot "docs\baselines\parity_daily"
New-Item -ItemType Directory -Path $outDir -Force | Out-Null

$stateSnapshot = Join-Path $outDir "state_snapshot_$ts.json"
$stateSnapshotMigrated = Join-Path $outDir "state_snapshot_${ts}_migrated.json"
$coverageOut = Join-Path $outDir "coverage_$ts.json"
$strictOut = Join-Path $outDir "strict_linked_$ts.json"
$inputHashOut = Join-Path $outDir "input_hash_$ts.json"
$liveVsOfflineOut = Join-Path $outDir "live_vs_offline_$ts.json"
$summaryOut = Join-Path $outDir "summary_$ts.json"
$latestOut = Join-Path $outDir "latest_summary.json"
$snapshotDir = Join-Path $repoRoot "outputs\live_feed_snapshots\$ts"

Write-Host "== Parity Daily Runner =="
Write-Host "repo: $repoRoot"
Write-Host "hours: $Hours"
Write-Host "thresholds: linked>=$LinkedRateThreshold strict_linked>=$StrictLinkedRateThreshold invalid<=$InvalidRateThreshold input_hash>=$InputHashMatchRateThreshold"

if (-not $SkipDataSync) {
    Write-Host "`n[1/5] 数据同步 ..."
    python ".\scripts\sync_backtest_data_daily.py" --out "docs/baselines/parity_daily/data_sync_$ts.json" | Out-Host
} else {
    Write-Host "`n[1/5] 数据同步 (skip)"
}

if ([string]::IsNullOrWhiteSpace($WindowStartUtc) -or [string]::IsNullOrWhiteSpace($WindowEndUtc)) {
    $windowEnd = (Get-Date).ToUniversalTime()
    $windowStart = $windowEnd.AddHours(-1 * $Hours)
    $WindowStartUtc = $windowStart.ToString("yyyy-MM-ddTHH:mm:ss+00:00")
    $WindowEndUtc = $windowEnd.ToString("yyyy-MM-ddTHH:mm:ss+00:00")
}

Write-Host "`n[2/5] 解析 state 路径并快照 ..."
$resolvedStatePath = $StatePath
if ([string]::IsNullOrWhiteSpace($resolvedStatePath)) {
    if (-not [string]::IsNullOrWhiteSpace($env:V5_STATE_DIR)) {
        $resolvedStatePath = Join-Path $env:V5_STATE_DIR "state.json"
    }
}
if ([string]::IsNullOrWhiteSpace($resolvedStatePath)) {
    $stateDir = python -c "from dashboard.state import STATE_DIR; print(STATE_DIR)" 2>$null
    $stateDir = ($stateDir | Select-Object -First 1).Trim()
    if (-not [string]::IsNullOrWhiteSpace($stateDir)) {
        $resolvedStatePath = Join-Path $stateDir "state.json"
    }
}
if ([string]::IsNullOrWhiteSpace($resolvedStatePath)) {
    $resolvedStatePath = Join-Path $repoRoot "state_live\state.json"
}
if (-not (Test-Path $resolvedStatePath)) {
    throw "state.json not found: $resolvedStatePath"
}
Copy-Item -Force $resolvedStatePath $stateSnapshot
Copy-Item -Force $stateSnapshot $stateSnapshotMigrated
Write-Host "state: $resolvedStatePath"
Write-Host "snapshot: $stateSnapshot"

Write-Host "`n[3/5] state 字段迁移（补齐 strict linked 对账链）..."
python ".\scripts\migrate_state_parity_fields.py" `
    --state $stateSnapshotMigrated `
    --window-start-utc $WindowStartUtc `
    --window-end-utc $WindowEndUtc `
    --match-lookback-seconds $MatchLookbackSeconds `
    --apply `
    | Out-Host

Write-Host "`n[snapshot] 生成回放输入快照 ..."
python ".\scripts\capture_live_feed_snapshot.py" `
    --window-start-utc $WindowStartUtc `
    --window-end-utc $WindowEndUtc `
    --out-dir $snapshotDir `
    | Out-Host

Write-Host "`n[snapshot] 校验 run_v5 输入 hash 一致性 ..."
$barsDir = Join-Path $snapshotDir "bars"
if (Test-Path $barsDir) {
    python ".\scripts\check_input_hash_match.py" `
        --replay-feed $snapshotDir `
        --window-start-utc $WindowStartUtc `
        --window-end-utc $WindowEndUtc `
        --out $inputHashOut `
        | Out-Host
} else {
    Write-Host "[WARN] snapshot bars not found, skip input hash check: $barsDir" -ForegroundColor Yellow
    $inputHashFallback = [ordered]@{
        summary = [ordered]@{
            input_hash_match_rate_pct = 0.0
            checked_coins = 0
            matched_coins = 0
            skipped = $true
        }
    }
    $inputHashFallback | ConvertTo-Json -Depth 5 | Set-Content -Path $inputHashOut -Encoding UTF8
}

# Force snapshot as replay source for all subsequent Python processes in this runner.
$env:REPLAY_FEED_PATH = $snapshotDir

Write-Host "`n[4/5] coverage 报表 ..."
python ".\scripts\report_parity_coverage.py" `
    --state $stateSnapshotMigrated `
    --window-start-utc $WindowStartUtc `
    --window-end-utc $WindowEndUtc `
    --out $coverageOut `
    | Out-Host

Write-Host "`n[5/5] strict linked 报表 ..."
python ".\scripts\strict_linked_parity_report.py" `
    --state $stateSnapshotMigrated `
    --window-start-utc $WindowStartUtc `
    --window-end-utc $WindowEndUtc `
    --out $strictOut | Out-Host

Write-Host "`n[extra] live vs offline 复盘（strategy_chain）..."
python ".\scripts\compare_live_vs_offline_last24h.py" `
    --window-start-utc $WindowStartUtc `
    --window-end-utc $WindowEndUtc `
    --offline-mode strategy_chain `
    --strict-comparable-only `
    --replay-feed $snapshotDir `
    --out $liveVsOfflineOut `
    | Out-Host

Write-Host "`n[CI] 读取报表并执行阈值校验 ..."
$coverage = Get-Content $coverageOut -Raw | ConvertFrom-Json
$strict = Get-Content $strictOut -Raw | ConvertFrom-Json
$linkedRate = [double]$coverage.summary.linked_rate_pct
$invalidRate = [double]$coverage.summary.invalid_rate_pct
$strictLinkedRate = [double]$strict.summary.strict_linked_rate_pct
$dupLifecycle = [int]$strict.summary.duplicate_lifecycle_rows
$inputHash = Get-Content $inputHashOut -Raw | ConvertFrom-Json
$inputHashRate = 0.0
if ($null -ne $inputHash.summary -and $null -ne $inputHash.summary.input_hash_match_rate_pct) {
    $inputHashRate = [double]$inputHash.summary.input_hash_match_rate_pct
} elseif ($null -ne $inputHash.input_hash_match_rate_pct) {
    $inputHashRate = [double]$inputHash.input_hash_match_rate_pct
}

$summary = [ordered]@{
    generated_at_local = (Get-Date).ToString("s")
    hours = $Hours
    window_start_utc = $WindowStartUtc
    window_end_utc = $WindowEndUtc
    state_path = $resolvedStatePath
    state_snapshot = $stateSnapshot
    state_snapshot_migrated = $stateSnapshotMigrated
    linked_rate_pct = $linkedRate
    invalid_rate_pct = $invalidRate
    strict_linked_rate_pct = $strictLinkedRate
    input_hash_match_rate_pct = $inputHashRate
    duplicate_lifecycle_rows = $dupLifecycle
    linked_rate_threshold = $LinkedRateThreshold
    invalid_rate_threshold = $InvalidRateThreshold
    strict_linked_rate_threshold = $StrictLinkedRateThreshold
    input_hash_match_rate_threshold = $InputHashMatchRateThreshold
    match_lookback_seconds = $MatchLookbackSeconds
    replay_feed_dir = $snapshotDir
    coverage_report = $coverageOut
    strict_report = $strictOut
    input_hash_report = $inputHashOut
    live_vs_offline_report = $liveVsOfflineOut
}
$summary | ConvertTo-Json -Depth 5 | Set-Content -Path $summaryOut -Encoding UTF8
$summary | ConvertTo-Json -Depth 5 | Set-Content -Path $latestOut -Encoding UTF8

Write-Host "`n== Summary =="
Get-Content $summaryOut | Out-Host

$failed = $false
if ($linkedRate -lt $LinkedRateThreshold) {
    Write-Host "[FAIL] linked_rate $linkedRate < $LinkedRateThreshold" -ForegroundColor Red
    $failed = $true
}
if ($invalidRate -gt $InvalidRateThreshold) {
    Write-Host "[FAIL] invalid_rate $invalidRate > $InvalidRateThreshold" -ForegroundColor Red
    $failed = $true
}
if ($strictLinkedRate -lt $StrictLinkedRateThreshold) {
    Write-Host "[FAIL] strict_linked_rate $strictLinkedRate < $StrictLinkedRateThreshold" -ForegroundColor Red
    $failed = $true
}
if ($inputHashRate -lt $InputHashMatchRateThreshold) {
    Write-Host "[FAIL] input_hash_match_rate $inputHashRate < $InputHashMatchRateThreshold" -ForegroundColor Red
    $failed = $true
}
if ($dupLifecycle -gt 0) {
    Write-Host "[FAIL] duplicate lifecycle rows: $dupLifecycle" -ForegroundColor Red
    $failed = $true
}

if ($failed) {
    Remove-Item Env:REPLAY_FEED_PATH -ErrorAction SilentlyContinue
    exit 1
}

Remove-Item Env:REPLAY_FEED_PATH -ErrorAction SilentlyContinue
Write-Host "[OK] parity daily checks passed (coverage + strict linked)"
exit 0
