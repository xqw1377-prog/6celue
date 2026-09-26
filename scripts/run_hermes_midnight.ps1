param(
    [switch]$NoLLM,
    [switch]$NoAutoSync,
    [int]$Days = 30,
    [string]$Pool12Meta = "",
    [string]$ParityReport = "",
    [string]$Out = ""
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

$pythonExe = "python"
$venvPy = Join-Path $repoRoot ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $venvPy) { $pythonExe = $venvPy }

$env:V5_DIAGNOSTICS_LOG_DISABLE = "1"
if (-not $env:V5_STATE_DIR) {
    $env:V5_STATE_DIR = Join-Path $repoRoot "state_live"
}

$cmd = @("scripts/hermes_midnight_review.py", "--days", "$Days")
if (-not $NoAutoSync) {
    $cmd += "--auto-sync"
}
if (-not $NoLLM) {
    $cmd += "--use-llm"
}
if (-not [string]::IsNullOrWhiteSpace($Pool12Meta)) {
    $cmd += @("--pool12-meta", $Pool12Meta)
}
if (-not [string]::IsNullOrWhiteSpace($ParityReport)) {
    $cmd += @("--parity-report", $ParityReport)
}
if (-not [string]::IsNullOrWhiteSpace($Out)) {
    $cmd += @("--out", $Out)
}

Write-Host ("=" * 70) -ForegroundColor Cyan
Write-Host "Hermes Midnight Review Runner" -ForegroundColor Cyan
Write-Host ("=" * 70) -ForegroundColor Cyan
Write-Host "Python: $pythonExe" -ForegroundColor Gray
Write-Host "StateDir: $($env:V5_STATE_DIR)" -ForegroundColor Gray
Write-Host "Args: $($cmd -join ' ')" -ForegroundColor Gray
Write-Host "" 

& $pythonExe @cmd

Write-Host ""
Write-Host "[OK] Hermes midnight review completed." -ForegroundColor Green
