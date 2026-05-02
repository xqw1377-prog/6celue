$Testnet = $false
$DryRun = $false
$PassOnly = $false
$Loose = $false
$Sweep7 = $false
$Trade10 = $false
$Leverage = 60
$RiskUSD = 20.0

for ($i = 0; $i -lt $args.Count; $i++) {
    $a = [string]$args[$i]
    if ($a -eq "-Testnet") { $Testnet = $true; continue }
    if ($a -eq "-DryRun") { $DryRun = $true; continue }
    if ($a -eq "-PassOnly") { $PassOnly = $true; continue }
    if ($a -eq "-Loose") { $Loose = $true; continue }
    if ($a -eq "-Sweep7") { $Sweep7 = $true; continue }
    if ($a -eq "-Trade10") { $Trade10 = $true; continue }
    if ($a -eq "-Leverage" -and ($i + 1) -lt $args.Count) { $i++; $Leverage = [int]$args[$i]; continue }
    if ($a -eq "-RiskUSD" -and ($i + 1) -lt $args.Count) { $i++; $RiskUSD = [double]$args[$i]; continue }
}

# 交易链启动脚本 - 多档白名单（v1，规则化）
# 基于 docs/TRADING_CHAIN_SYNC_v1.md 验证通过的币种
#
# 当前 live 白名单：基于最新组合/单币验收保留 6 币
#   Live Approved (6): DOGE, XRP, WLD, ETH, LTC, RENDER
#
# 用法:
#   .\start_trading_chain_15coins.ps1                       # 默认 live 模式（6 币）
#   .\start_trading_chain_15coins.ps1 -PassOnly             # 只跑 6 币 live approved
#   .\start_trading_chain_15coins.ps1 -DryRun               # 干跑验证（不下单）
#   .\start_trading_chain_15coins.ps1 -Testnet              # testnet 测试
#   .\start_trading_chain_15coins.ps1 -Loose                # 使用旧版宽松模式（21 币，含灰色地带）

$ErrorActionPreference = "Stop"

# 6 币 live approved 白名单
$whitelistPassOnlyStr = 'DOGEUSDT XRPUSDT WLDUSDT ETHUSDT LTCUSDT RENDERUSDT'

# Live14 sweep best_pass=7 (run_20260429_111217): base PASS 4 + improved 3
$whitelistSweep7Str = 'HYPEUSDT ETHUSDT XRPUSDT LTCUSDT ADAUSDT SOLUSDT SUIUSDT'

# 上线交易区 10 币：7 sweep + (RENDER, TIA, WLD)
$whitelistTrade10Str = 'HYPEUSDT ETHUSDT XRPUSDT LTCUSDT ADAUSDT SOLUSDT SUIUSDT RENDERUSDT TIAUSDT WLDUSDT'
# BTC 仅作为 master 数据源（不进 allowlist，不允许开仓）
$btcMasterStr = 'BTCUSDT'

# 默认白名单与 live approved 保持一致
$whitelistStrict12Str = $whitelistPassOnlyStr

# 21 币宽松白名单（含 9 币灰色地带）
$whitelistLooseStr = 'DOGEUSDT ADAUSDT FETUSDT ETHUSDT XRPUSDT LTCUSDT SOLUSDT XMRUSDT SUIUSDT WLDUSDT RENDERUSDT TIAUSDT HYPEUSDT AVAXUSDT BCHUSDT BTCUSDT ENAUSDT LINKUSDT NEARUSDT OPUSDT ORDIUSDT TAOUSDT'

$whitelistStr = $whitelistStrict12Str
$mode_desc = 'live approved 模式（6 币）'
if ($PassOnly) { $whitelistStr = $whitelistPassOnlyStr; $mode_desc = 'live approved 模式（6 币）' }
if ($Sweep7) { $whitelistStr = $whitelistSweep7Str; $mode_desc = 'Live14 sweep 上架（7 币）' }
if ($Trade10) { $whitelistStr = ($whitelistTrade10Str + ' ' + $btcMasterStr); $mode_desc = '交易区上架（10 币）+ BTC master' }
if ($Loose) { $whitelistStr = $whitelistLooseStr; $mode_desc = '宽松模式（21 币）' }

if ($null -eq $whitelistStr) { $whitelistStr = "" }
$whitelist = $whitelistStr.Split(" ", [System.StringSplitOptions]::RemoveEmptyEntries)

$mode = if ($DryRun) { "DRY RUN" } elseif ($Testnet) { "TESTNET" } else { "LIVE" }

Write-Host "="*70 -ForegroundColor Cyan
Write-Host "V5 Trading Chain - $mode_desc (v1)" -ForegroundColor Cyan
Write-Host "Mode: $mode | Symbols: $($whitelist.Count)" -ForegroundColor Cyan
Write-Host "="*70 -ForegroundColor Cyan
Write-Host ""

# 验证 config 文件存在
Write-Host "[Check] Verifying config files..." -ForegroundColor Yellow
$missing = @()
foreach ($sym in $whitelist) {
    $coin = $sym -replace "USDT$", ""
    $cfg = "config/strategies/${coin}02_golden.json"
    if (-not (Test-Path $cfg)) {
        $missing += $coin
    }
}
if ($missing.Count -gt 0) {
    Write-Host "[ERROR] Missing configs: $($missing -join ', ')" -ForegroundColor Red
    exit 1
}
Write-Host "[OK] All $($whitelist.Count) coin configs present" -ForegroundColor Green
Write-Host ""

# 显示白名单
Write-Host "[Whitelist] Active symbols:" -ForegroundColor Yellow
foreach ($sym in $whitelist) {
    Write-Host "  - $sym" -ForegroundColor Gray
}
Write-Host ""

# 设置环境变量（确保白名单生效 + dashboard 共享目录）
$env:V5_ACTIVE_SYMBOLS = $whitelist -join ","
$env:V5_STATE_DIR = "c:\Users\xqw13\6celue_v5\state_live"
$env:DISABLE_NEW_OPENS = "0"
$env:OPEN_ALLOW_TIERS = "SA"
$env:V5_DISABLE_TRADECHAIN_RISK = "1"
$env:V5_SKIP_EXCHANGE_SETUP = "1"
if ($DryRun) {
    $env:LIVE_TRADING = "false"
} else {
    $env:LIVE_TRADING = "true"
}
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$env:V5_LIVE_FEED_RECORD_DIR = "outputs/live_feed_snapshots/trading_chain_$stamp"

Write-Host "[Launch] Starting trading chain..." -ForegroundColor Green
Write-Host "Symbols: $($whitelist -join ' ')" -ForegroundColor Gray
Write-Host ""

if ($Testnet) {
    if (-not $DryRun) {
        & python main_v5.py --symbols $whitelist --leverage $Leverage --risk-usd $RiskUSD --testnet --live
    } else {
        & python main_v5.py --symbols $whitelist --leverage $Leverage --risk-usd $RiskUSD --testnet
    }
} else {
    if (-not $DryRun) {
        & python main_v5.py --symbols $whitelist --leverage $Leverage --risk-usd $RiskUSD --live
    } else {
        & python main_v5.py --symbols $whitelist --leverage $Leverage --risk-usd $RiskUSD
    }
}

Write-Host ""
Write-Host "[Exit] Trading chain stopped" -ForegroundColor Cyan
