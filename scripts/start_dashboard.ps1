$ErrorActionPreference = "Stop"

$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONUNBUFFERED = "1"
$env:DASHBOARD_AUTOREFRESH = "1"
# 自动刷新间隔（秒）；默认 30，减轻整页重跑时的暗屏感
if (-not $env:DASHBOARD_AUTOREFRESH_SEC -or [string]::IsNullOrWhiteSpace([string]$env:DASHBOARD_AUTOREFRESH_SEC)) {
  $env:DASHBOARD_AUTOREFRESH_SEC = "30"
}
$env:V5_DASHBOARD_TZ_OFFSET_HOURS = "8"
$env:V5_MAX_EXECUTION_EVENTS = "500"
# Avoid proxy for local Streamlit self-check / refresh.
$noProxy = [string]$env:NO_PROXY
if ([string]::IsNullOrWhiteSpace($noProxy)) {
  $env:NO_PROXY = "127.0.0.1,localhost"
}
$env:no_proxy = $env:NO_PROXY

if (-not $env:V5_STATE_DIR -or [string]::IsNullOrWhiteSpace([string]$env:V5_STATE_DIR)) {
  $repo0 = Split-Path $PSScriptRoot -Parent
  $env:V5_STATE_DIR = (Join-Path $repo0 "state_live")
}

$repo = Split-Path $PSScriptRoot -Parent
Set-Location $repo
$pyCandidate = Join-Path $repo ".venv\Scripts\python.exe"
$py = "python"
if (Test-Path $pyCandidate) {
  $py = $pyCandidate
}
$pidsDir = Join-Path $env:V5_STATE_DIR "pids"
New-Item -ItemType Directory -Path $pidsDir -Force | Out-Null
$pidPath = Join-Path $pidsDir "dashboard.pid"

$logsDir = Join-Path $env:V5_STATE_DIR "logs"
New-Item -ItemType Directory -Path $logsDir -Force | Out-Null
$ts = Get-Date -Format "yyyyMMdd_HHmmss"
$stdoutPath = Join-Path $logsDir ("dashboard_" + $ts + ".out.log")
$stderrPath = Join-Path $logsDir ("dashboard_" + $ts + ".err.log")
New-Item -ItemType File -Path $stdoutPath -Force | Out-Null
New-Item -ItemType File -Path $stderrPath -Force | Out-Null

$stArgs = @("-m","streamlit","run","dashboard\app.py","--server.port","8501","--server.address","127.0.0.1")
$proc = Start-Process -FilePath $py -ArgumentList $stArgs -WindowStyle Hidden -PassThru -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath
Set-Content -Path $pidPath -Value $proc.Id -Encoding ascii
Write-Host ("[OK] dashboard pid=" + $proc.Id + " url=http://127.0.0.1:8501")
Wait-Process -Id $proc.Id
