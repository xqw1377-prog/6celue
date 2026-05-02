$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$stateDir = Join-Path $root "state_live"
$packPath = Join-Path $stateDir "strategy_pack.json"

if (-not (Test-Path $packPath)) {
  Write-Error "strategy_pack.json not found: $packPath"
}

$env:V5_STATE_DIR = $stateDir
$env:V5_STRATEGY_PACK_PATH = $packPath
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONUNBUFFERED = "1"

Get-CimInstance Win32_Process |
  Where-Object { $_.CommandLine -match "python" -and $_.CommandLine -match "main_v5\.py" } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

Start-Sleep -Seconds 1

& "$PSScriptRoot\\start_live14_strategy_only.ps1"
