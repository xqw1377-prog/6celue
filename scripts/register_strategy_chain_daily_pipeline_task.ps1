param(
    [string]$TaskName = "StrategyChainDailyPipeline",
    [string]$Time = "00:30",
    [switch]$UseLLM,
    [switch]$RunOptimize,
    [string]$OptimizeScope = "chain",
    [int]$OptimizeIters = 200
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$runner = Join-Path $repoRoot "scripts\run_strategy_chain_daily_pipeline.ps1"
if (-not (Test-Path -LiteralPath $runner)) {
    throw "Runner script not found: $runner"
}

$argList = @(
    "-NoProfile",
    "-ExecutionPolicy", "Bypass",
    "-File", ('"' + $runner + '"')
)
if ($UseLLM) { $argList += "-UseLLM" }
if ($RunOptimize) { $argList += "-RunOptimize" }
if ($OptimizeScope) { $argList += "-OptimizeScope"; $argList += $OptimizeScope }
if ($OptimizeIters -gt 0) { $argList += "-OptimizeIters"; $argList += "$OptimizeIters" }
$argString = ($argList -join " ")

$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $argString -WorkingDirectory $repoRoot
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
Write-Host "[OK] Scheduled task registered: $TaskName @ $Time" -ForegroundColor Green
Write-Host "Command: powershell.exe $argString" -ForegroundColor Gray
