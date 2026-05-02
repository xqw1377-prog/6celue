# ==========================================================================
# SAFE START (observation mode) - main_v5.py
# --------------------------------------------------------------------------
# 此脚本会把 DISABLE_NEW_OPENS=1 注入进程，确保即使策略判定开仓，
# 实盘也不会下新单，只会同步既有持仓 / 保护单 / 看板状态。
#
# 适合场景：
#   - 策略正在排查期，不想再新增风险敞口
#   - 想观察信号流但不想真下单
#
# 使用：
#   powershell -ExecutionPolicy Bypass -File .\safe_start_live.ps1
# ==========================================================================

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$env:DISABLE_NEW_OPENS = "1"
$env:LIVE_TRADING = "true"

Write-Host "=============================================" -ForegroundColor Yellow
Write-Host "SAFE START: DISABLE_NEW_OPENS=1 (no new opens)" -ForegroundColor Yellow
Write-Host "LIVE_TRADING=true  (仅同步现有持仓与保护单)" -ForegroundColor Yellow
Write-Host "=============================================" -ForegroundColor Yellow

$symbols = @(
    "BTCUSDT","ETHUSDT","SOLUSDT","XRPUSDT","LTCUSDT",
    "DOGEUSDT","ADAUSDT","LINKUSDT","SUIUSDT","AAVEUSDT",
    "XMRUSDT","ORDIUSDT","HYPEUSDT","ENAUSDT","FETUSDT"
)

python main_v5.py --live --symbols @symbols
