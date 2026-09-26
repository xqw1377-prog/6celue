param(
    [string]$TaskName = "HermesMidnightReview",
    [string]$Time = "00:05",
    [switch]$NoLLM,
    [switch]$NoAutoSync
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$runner = Join-Path $repoRoot "scripts\run_hermes_midnight.ps1"
if (-not (Test-Path -LiteralPath $runner)) {
    throw "Runner script not found: $runner"
}

$argList = @(
    "-NoProfile",
    "-ExecutionPolicy", "Bypass",
    "-File", ('"' + $runner + '"')
)
if ($NoLLM) {
    $argList += "-NoLLM"
}
if ($NoAutoSync) {
    $argList += "-NoAutoSync"
}
$argString = ($argList -join " ")

$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $argString -WorkingDirectory $repoRoot
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest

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
Write-Host "Command: powershell.exe $argString" -ForegroundColor Gray
