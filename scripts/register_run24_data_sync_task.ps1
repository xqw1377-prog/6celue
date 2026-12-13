param(
    [string]$TaskName = "Run24DataSync",
    [string]$Time = "00:00",
    [double]$Years = 4.0,
    [double]$MinFreshHours = 6.0
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$pythonScript = Join-Path $repoRoot "scripts\sync_backtest_data_daily.py"
if (-not (Test-Path -LiteralPath $pythonScript)) {
    throw "Sync script not found: $pythonScript"
}

$pythonExe = "python.exe"
$venvPy = Join-Path $repoRoot ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $venvPy) {
    $pythonExe = $venvPy
}

$argList = @(
    ('"' + $pythonScript + '"'),
    "--years", "$Years",
    "--min-fresh-hours", "$MinFreshHours",
    "--out", ('"' + (Join-Path $repoRoot "docs\baselines\data_sync_latest.json") + '"')
)
$argString = ($argList -join " ")

$action = New-ScheduledTaskAction -Execute $pythonExe -Argument $argString -WorkingDirectory $repoRoot
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 3)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

try {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
    $registered = Get-ScheduledTask -TaskName $TaskName -ErrorAction Stop
    if (-not $registered) {
        throw "Task registration returned no task object."
    }
}
catch {
    throw "Failed to register scheduled task '$TaskName': $($_.Exception.Message)"
}

Write-Host "[OK] Scheduled task registered." -ForegroundColor Green
Write-Host "TaskName: $TaskName" -ForegroundColor Gray
Write-Host "Time: $Time" -ForegroundColor Gray
Write-Host "Python: $pythonExe" -ForegroundColor Gray
Write-Host "Command: $pythonExe $argString" -ForegroundColor Gray
