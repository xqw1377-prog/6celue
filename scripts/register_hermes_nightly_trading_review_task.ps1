param(
    [string]$TaskName = "HermesNightlyTradingReview",
    [string]$Time = "23:55",
    [switch]$NoLLM,
    [double]$Hours = 24
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$runner = Join-Path $repoRoot "scripts\run_hermes_nightly_trading_review.ps1"
if (-not (Test-Path -LiteralPath $runner)) {
    throw "Runner script not found: $runner"
}

$argList = @(
    "-NoProfile",
    "-ExecutionPolicy", "Bypass",
    "-File", ('"' + $runner + '"'),
    "-Hours", "$Hours"
)
if ($NoLLM) {
    $argList += "-NoLLM"
}
$argString = ($argList -join " ")

$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $argString -WorkingDirectory $repoRoot
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null

Write-Host "[OK] Scheduled task registered." -ForegroundColor Green
Write-Host "TaskName: $TaskName" -ForegroundColor Gray
Write-Host "Time: $Time" -ForegroundColor Gray
Write-Host "Command: powershell.exe $argString" -ForegroundColor Gray

