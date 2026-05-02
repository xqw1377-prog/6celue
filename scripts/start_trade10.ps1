$ErrorActionPreference = 'Stop'

$repo = Split-Path $PSScriptRoot -Parent
Set-Location $repo

$stateDir = "c:\Users\xqw13\6celue_v5\state_live"
$env:V5_STATE_DIR = $stateDir
$env:DISABLE_NEW_OPENS = "0"
$env:BTC_MASTER_ONLY = "1"

$env:MAX_NOTIONAL_USD_PER_TRADE = "0"
$env:OPEN_ALLOW_TIERS = "SA"
$env:MAX_PROTECTIVE_ORDERS_PER_SYMBOL = "40"

$env:VPE_DECISION_ENABLE = "1"
$env:VPE_DYNAMIC_THRESH_ENABLE = "1"
$env:VPE_DYNAMIC_TREND_PCTL = "90"
$env:VPE_VACUUM_ENABLE = "0"
$env:VPE_RECHECK_ENABLE = "0"
$env:V5_SHADOW_DC_ENABLE = "1"
$env:V5_DIAGNOSTICS_LOG_DISABLE = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONUNBUFFERED = "1"

$env:V5_HERMES_STOPLOSS_ENABLE = "1"
$env:V5_HERMES_STOPLOSS_USE_LLM = "1"
$env:V5_HERMES_STOPLOSS_TIMEOUT_SEC = "15"
$env:V5_HERMES_STOPLOSS_MAX_STEP_PCT = "70"

$env:V5_HERMES_TAKEPROFIT_ENABLE = "1"
$env:V5_HERMES_TP_DD_STEP_PCT = "5"
$env:V5_HERMES_TP_MIN_BEST_ROI_PCT = "20"
$env:V5_CANCEL_ALL_ORDERS_AFTER_CLOSE = "1"
$env:V5_GEAR_MARK_THROTTLE_SEC = "10"

$allowFile = Join-Path $stateDir "open_allow_symbols.json"
if (-not (Test-Path $allowFile)) {
  throw "open_allow_symbols.json not found: $allowFile"
}

$allow = Get-Content $allowFile -Raw | ConvertFrom-Json
$syms = @()
if ($allow -and $allow.symbols) {
  $syms = @($allow.symbols | ForEach-Object { "$($_)".Trim().ToUpper() } | Where-Object { $_ -ne "" })
}
if (-not $syms -or $syms.Count -lt 1) {
  throw "open_allow_symbols.json has no symbols"
}

Write-Host ("Trade10 symbols: " + ($syms -join " "))

python main_v5.py --live --leverage 60 --max-notional-usd 0 --symbols BTCUSDT @syms

