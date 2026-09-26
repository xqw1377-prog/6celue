$ErrorActionPreference = 'Stop'

$repo = Split-Path $PSScriptRoot -Parent
Set-Location $repo

if (-not $env:V5_STATE_DIR -or $env:V5_STATE_DIR.Trim() -eq "") {
  $env:V5_STATE_DIR = (Join-Path $repo "state_live")
}

function Stop-ByPidFile {
  param(
    [Parameter(Mandatory = $true)][string]$PidPath
  )
  if (-not (Test-Path $PidPath)) { return }
  $pidText = (Get-Content $PidPath -ErrorAction SilentlyContinue | Select-Object -First 1)
  if (-not $pidText) { return }
  $procId = 0
  try { $procId = [int]$pidText } catch { $procId = 0 }
  if ($procId -le 0) { return }
  try {
    $p = Get-Process -Id $procId -ErrorAction Stop
    Write-Host ("Stopping PID " + $procId + ": " + $p.ProcessName)
    Stop-Process -Id $procId -Force -ErrorAction Stop
  } catch {
    Remove-Item -Force -ErrorAction SilentlyContinue $PidPath | Out-Null
  }
}

$pidsDir = Join-Path $env:V5_STATE_DIR "pids"
$dashPid = Join-Path $pidsDir "dashboard.pid"
$livePid = Join-Path $pidsDir "live.pid"
Stop-ByPidFile $dashPid
Stop-ByPidFile $livePid

Start-Sleep -Seconds 2

# event_state.json is a live freeze control plane. Never delete it on restart.
$esPath = Join-Path $env:V5_STATE_DIR "event_state.json"
if (-not (Test-Path $esPath)) {
  throw ("[restart_live14] REFUSE: event_state.json missing (UNKNOWN != NORMAL). Will not mint NORMAL.")
}
$es = Get-Content -Raw -Path $esPath | ConvertFrom-Json
$esMode = [string]$es.mode
Write-Host ("[restart_live14] preserving event_state mode={0} reason={1}" -f $esMode, [string]$es.reason)
$validModes = @("NORMAL","REDUCE_ONLY","PANIC_EXIT","PANIC","RESTART","FORCE_LONG","FORCE_SHORT","MARK_PARITY_WINDOW")
if (-not $esMode -or @("UNKNOWN","MISSING","UNREADABLE") -contains $esMode.ToUpper() -or ($validModes -notcontains $esMode.ToUpper())) {
  throw ("[restart_live14] REFUSE: event_state.mode=" + $esMode + " fail-closed")
}

Start-Process -WorkingDirectory $repo -WindowStyle Hidden -FilePath "powershell" -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "scripts\\start_dashboard.ps1")
Start-Sleep -Seconds 1
Start-Process -WorkingDirectory $repo -WindowStyle Hidden -FilePath "powershell" -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "scripts\\start_live14.ps1")

Start-Sleep -Seconds 2
python .\\scripts\\health_check_live.py --wait-seconds 160 --expect-agents 0 --max-state-age-seconds 20 --require-balance
if ($LASTEXITCODE -ne 0) {
  throw ("health_check_live.py failed with exit code " + $LASTEXITCODE)
}
Write-Host "[OK] Restart launched and healthy (dashboard + live24 monitored / live23 tradable)."
