param(
    [switch]$NoLLM,
    [double]$Hours = 24,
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

$cmd = @("scripts/hermes_nightly_trading_review.py", "--hours", "$Hours")
if ($NoLLM) {
    $cmd += "--no-llm"
} else {
    $cmd += "--use-llm"
}
if (-not [string]::IsNullOrWhiteSpace($Out)) {
    $cmd += @("--out", $Out)
}

Write-Host ("=" * 70) -ForegroundColor Cyan
Write-Host "Hermes Nightly Trading Review Runner" -ForegroundColor Cyan
Write-Host ("=" * 70) -ForegroundColor Cyan
Write-Host "Python: $pythonExe" -ForegroundColor Gray
Write-Host "StateDir: $($env:V5_STATE_DIR)" -ForegroundColor Gray
Write-Host "Args: $($cmd -join ' ')" -ForegroundColor Gray
Write-Host ""

& $pythonExe @cmd

Write-Host ""
Write-Host "[OK] Hermes nightly trading review completed." -ForegroundColor Green

