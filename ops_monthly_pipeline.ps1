$ErrorActionPreference = "Stop"

$repo = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $repo

$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python) {
    if (Test-Path "C:\Python314\python.exe") { $python = "C:\Python314\python.exe" }
}
if (-not $python) {
    $python = (Get-Command py -ErrorAction SilentlyContinue).Source
    if ($python) { $python = "$python -3" }
}
if (-not $python) { throw "python not found in PATH and no fallback python.exe found" }

$ts = Get-Date -Format "yyyyMMdd_HHmmss"
$outDir = Join-Path $repo "outputs\ops_runs\monthly_$ts"
New-Item -ItemType Directory -Force -Path $outDir | Out-Null

$log = Join-Path $outDir "run.log"

& $python scripts\pipeline_monthly_pool12.py --days 30 --phase-b --wide --allow-tiers SA *>> $log

Write-Host ("[OK] monthly pipeline done: " + $outDir)
