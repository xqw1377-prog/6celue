# 每日策略链 vs 实盘 真实数据反向验证 — Windows 调度入口
#
# 建议挂 Windows 任务计划程序：
#   触发：每天 UTC 00:30 (= 北京 08:30)
#   动作：powershell.exe -ExecutionPolicy Bypass -File <此脚本绝对路径>
#
# 退出码：
#   0  PASS（Track A 全绿 / Track B 完成诊断）
#   1  Track A FAIL（strict acceptance 不满足，已写 alert）
#   2  Track A 强制要求但录制缺失
#   3  管线异常
#
# 行为：默认自动 fallback 到 Track B 诊断；如想强制 Track A，加 -RequireTrackA

param(
    [switch]$RequireTrackA = $false,
    [string]$WindowStartUtc = "",
    [string]$WindowEndUtc = "",
    [string]$SnapshotDir = "",
    [int]$RetentionDays = 90
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$pyExe = "python"
$pyArgs = @(
    "scripts/run_daily_strategy_chain_verification.py",
    "--retention-days", "$RetentionDays"
)
if ($RequireTrackA) { $pyArgs += "--require-track-a" }
if ($WindowStartUtc) { $pyArgs += @("--window-start-utc", $WindowStartUtc) }
if ($WindowEndUtc) { $pyArgs += @("--window-end-utc", $WindowEndUtc) }
if ($SnapshotDir) { $pyArgs += @("--snapshot-dir", $SnapshotDir) }

Write-Host "[$(Get-Date -Format 'u')] Running daily strategy_chain verification..." -ForegroundColor Cyan
& $pyExe @pyArgs
$rc = $LASTEXITCODE

# 自有日志（便于 Task Scheduler History 之外的可读追溯）
$logDir = Join-Path $root "outputs/alerts"
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
$logLine = "{0} exit={1} require_track_a={2}" -f (Get-Date -Format 'u'), $rc, $RequireTrackA
Add-Content -Path (Join-Path $logDir "daily_verify_runs.log") -Value $logLine

exit $rc
