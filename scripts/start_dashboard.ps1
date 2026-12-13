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
$supervisorLog = Join-Path $logsDir "dashboard_supervisor.log"

function Write-SupervisorLog {
  param([string]$Message)
  $line = ("{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message)
  Write-Host $line
  [System.IO.File]::AppendAllText($supervisorLog, $line + [Environment]::NewLine)
}

function Get-PortOwner {
  try {
    $conn = Get-NetTCPConnection -State Listen -LocalPort 8501 -ErrorAction SilentlyContinue |
      Where-Object { $_.OwningProcess -gt 0 } |
      Select-Object -First 1
    if ($conn) { return [int]$conn.OwningProcess }
  } catch {}
  return 0
}

function Get-OtherSupervisors {
  Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    $_.ProcessId -ne $PID -and $_.Name -match 'powershell' -and $_.CommandLine -and $_.CommandLine -match 'start_dashboard\.ps1'
  }
}

function Get-ProcessStart {
  try {
    $existing = Get-Process -Id $childId -ErrorAction Stop
    if ($existing.StartTime) { return $existing.StartTime }
  } catch {}
  return Get-Date
}

function Clear-StalePid {
  param([int]$DeadId)
  if ($DeadId -le 0 -or -not (Test-Path $pidPath)) { return }
  $cur = [string](Get-Content $pidPath -ErrorAction SilentlyContinue | Select-Object -First 1)
  if ($cur.Trim() -eq [string]$DeadId) {
    Remove-Item -Force -ErrorAction SilentlyContinue $pidPath | Out-Null
  }
}

# watchdog file watcher crashed the process on Python 3.14 (_PySemaphore_Wakeup fatal error on websocket close)
$stArgs = @("-m","streamlit","run","dashboard\app.py","--server.port","8501","--server.address","127.0.0.1","--server.fileWatcherType","none","--server.runOnSave","false","--server.headless","true")

if (Get-OtherSupervisors) {
  Write-SupervisorLog "another dashboard supervisor is running; this one exits"
  exit 0
}

# 看板进程异常退出后由本脚本拉起。被人用 restart_live14 换掉时（端口已被新进程占用，
# 或已经有另一份 supervisor）则退出，避免两个看板抢 8501。
$fastFails = 0
while ($true) {
  $childId = 0
  $bornAt = Get-Date
  $owner = Get-PortOwner
  if ($owner -gt 0) {
    $childId = $owner
    Set-Content -Path $pidPath -Value $childId -Encoding ascii
    Write-SupervisorLog ("adopting existing dashboard pid=" + $childId + " url=http://127.0.0.1:8501")
    $bornAt = Get-ProcessStart
    try { Wait-Process -Id $childId -ErrorAction Stop } catch {
      Write-SupervisorLog ("adopted pid " + $childId + " already gone")
    }
  } else {
    $ts = Get-Date -Format "yyyyMMdd_HHmmss"
    $stdoutPath = Join-Path $logsDir ("dashboard_" + $ts + ".out.log")
    $stderrPath = Join-Path $logsDir ("dashboard_" + $ts + ".err.log")
    New-Item -ItemType File -Path $stdoutPath -Force | Out-Null
    New-Item -ItemType File -Path $stderrPath -Force | Out-Null
    try {
      $proc = Start-Process -FilePath $py -ArgumentList $stArgs -WindowStyle Hidden -PassThru -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath
      $childId = [int]$proc.Id
      Set-Content -Path $pidPath -Value $childId -Encoding ascii
      Write-SupervisorLog ("started dashboard pid=" + $childId + " url=http://127.0.0.1:8501")
      $bornAt = Get-ProcessStart
      Wait-Process -Id $childId
      Write-SupervisorLog ("dashboard pid=" + $childId + " exited code=" + $proc.ExitCode)
    } catch {
      Write-SupervisorLog ("dashboard start failed: " + $_.Exception.Message)
    }
  }

  $lived = ((Get-Date) - $bornAt).TotalSeconds
  if ($lived -lt 30) { $fastFails++ } else { $fastFails = 0 }

  # restart_live14 先杀看板再另起一份 supervisor；留出时间让新的那份接管。
  Write-SupervisorLog ("dashboard pid=" + $childId + " stopped after " + [int]$lived + "s; pause 8s")
  $resumeAt = (Get-Date).AddSeconds(8)
  while ((Get-Date) -lt $resumeAt) { Start-Sleep -Milliseconds 500 }
  if (Get-OtherSupervisors) {
    Write-SupervisorLog "replaced by another supervisor; exiting"
    break
  }
  $taken = Get-PortOwner
  if ($taken -gt 0 -and $taken -ne $childId) {
    Write-SupervisorLog ("port 8501 taken by pid=" + $taken + "; this supervisor exits")
    break
  }
  if ($fastFails -ge 5) {
    Clear-StalePid $childId
    Write-SupervisorLog "dashboard failed 5 times within 30s of each start; supervisor stops"
    break
  }
  if ($fastFails -gt 0) {
    $extra = [int]([Math]::Min(60, 5 * [Math]::Pow(2, $fastFails - 1)))
    Write-SupervisorLog ("fast exit #$fastFails, extra backoff ${extra}s")
    Start-Sleep -Seconds $extra
  }
  Write-SupervisorLog "restarting dashboard"
}
