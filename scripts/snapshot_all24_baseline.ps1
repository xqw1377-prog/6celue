$ErrorActionPreference = 'Stop'

$stamp = (Get-Date -Format 'yyyyMMdd_HHmmss')

$env:VPE_DECISION_ENABLE = "1"
$env:VPE_DYNAMIC_THRESH_ENABLE = "1"
$env:VPE_DYNAMIC_TREND_PCTL = "90"
$env:VPE_VACUUM_ENABLE = "0"
$env:VPE_RECHECK_ENABLE = "0"

$env:BASELINE_COINS = "HYPE,ENA,NEAR,TAO,LINK,AAVE,DOGE,ADA,XMR,SUI,FET,ORDI,SOL,ETH,XRP,LTC,AVAX,WLD,BNB,OP,TIA,RENDER,BTC,BCH"
$env:BASELINE_OUT_JSON = "docs/baselines/all24_baseline_$stamp.json"
$env:BASELINE_OUT_MD = "docs/baselines/all24_baseline_$stamp.md"

python -u -B scripts/generate_live14_baseline.py

Write-Host "Done: $env:BASELINE_OUT_MD"
