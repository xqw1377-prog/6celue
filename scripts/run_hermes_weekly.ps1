$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

python "scripts/hermes_v8_pipeline.py" `
  --results "outputs/v8_library_build/v8_run24_per_coin_20260429_052110/results.json" `
  --catalog "outputs/v8_mother_catalog/latest.json" `
  --loss-trades-dir "outputs/v8_loss_trades" `
  --out-dir "outputs/hermes_pipeline" `
  --target-wr-below 50 `
  --use-llm

Write-Host "Hermes weekly review completed."
