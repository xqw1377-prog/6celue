$ErrorActionPreference = 'Stop'

$repo = Split-Path $PSScriptRoot -Parent
Set-Location $repo

function Stop-ByCommandLineLike {
  param(
    [Parameter(Mandatory = $true)][string]$Pattern
  )
  $procs = Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like $Pattern }
  foreach ($p in $procs) {
    try {
      Write-Host ("Stopping PID " + $p.ProcessId + ": " + $p.CommandLine)
      Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop
    } catch {
      Write-Host ("Failed to stop PID " + $p.ProcessId + ": " + $_.Exception.Message)
    }
  }
}

Stop-ByCommandLineLike "*streamlit run dashboard\app.py*"
Stop-ByCommandLineLike "*streamlit*dashboard\app.py*8501*"
Stop-ByCommandLineLike "*\6celue_v5\main_v5.py*--live*"
Stop-ByCommandLineLike "* main_v5.py*--live*"

Start-Sleep -Seconds 2

Start-Process -FilePath "powershell" -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "scripts\\start_dashboard.ps1") -WindowStyle Normal
Start-Sleep -Seconds 1
Start-Process -FilePath "powershell" -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "scripts\\start_live14.ps1") -WindowStyle Normal
