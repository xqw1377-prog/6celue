param(
    [string]$ReportDir = "",
    [switch]$SkipDataSync
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

if ([string]::IsNullOrWhiteSpace($ReportDir)) {
    $ts = Get-Date -Format "yyyyMMdd_HHmmss"
    $ReportDir = Join-Path $repoRoot "docs\baselines\daily_replay"
}
New-Item -ItemType Directory -Path $ReportDir -Force | Out-Null

Write-Host "==" -ForegroundColor Cyan
Write-Host "  V5 每日回跑验证"
Write-Host "  BTC不参与交易, 23币回放复盘"
Write-Host "==" -ForegroundColor Cyan

if (-not $SkipDataSync) {
    Write-Host "[1/5] 数据同步..."
    python scripts/sync_backtest_data_daily.py --interval 3m --years 4 --min-fresh-hours 6 --out "$ReportDir/data_sync.json"
} else {
    Write-Host "[1/5] 数据同步 (SKIP)"
}

$coins = "AAVE,ADA,AVAX,BCH,BNB,DOGE,ENA,ETH,FET,HYPE,LINK,LTC,NEAR,OP,ORDI,RENDER,SOL,SUI,TAO,TIA,WLD,XMR,XRP"

Write-Host "[2/5] 23币回跑 (无BTC)..."
$outJson = "$ReportDir\backtest_results.json"
python run_v5.py --skip-sync --coin $coins.Split(",") --json 2>&1 | Out-File -FilePath $outJson -Encoding UTF8

Write-Host "[3/5] 输出指标..."
python -c "
import json
d = json.load(open('$outJson'.replace('\\', '/'), encoding='utf-8'))
coins = sorted(d.keys())
print(f'完成: {len(coins)} 币')
for c in coins:
    m = d[c]
    print(f'  {c:>6}: WR={m[\"wr\"]*100:>5.1f}% PF={m[\"pf\"]:>5.2f} Ann={m[\"ann_pct\"]:>7.1f}% DD={m[\"dd_pct\"]:>5.1f}% Trades={m[\"n_trades\"]}')
"

Write-Host "[4/5] 对比前日基线..."
$baseline = Get-ChildItem "$ReportDir\..\daily_replay\*.json" | Sort-Object LastWriteTime -Descending | Select-Object -Skip 1 -First 1
if ($baseline) {
    python -c "
import json
d1 = json.load(open(r'$outJson', encoding='utf-8'))
d2 = json.load(open(r'$($baseline.FullName)', encoding='utf-8'))
print('对比前日:')
for c in sorted(d1.keys()):
    if c in d2:
        wr1 = d1[c]['wr']*100; wr2 = d2[c]['wr']*100
        pf1 = d1[c]['pf']; pf2 = d2[c]['pf']
        diff_wr = wr1 - wr2
        diff_pf = pf1 - pf2
        print(f'  {c:>6}: WR {wr1:>5.1f}%({diff_wr:+.1f}) PF {pf1:>5.2f}({diff_pf:+.2f})')
"
} else {
    Write-Host "  无前日基线, 跳过对比"
}

Write-Host "[5/5] 生成报告摘要..."
$summary = @{
    generated_at = (Get-Date -Format "o")
    coins = 23
    exclude_btc = $true
    report = $outJson
} | ConvertTo-Json
$summary | Out-File -FilePath "$ReportDir\summary.json" -Encoding UTF8

Write-Host ""
Write-Host "[OK] 每日回跑完成" -ForegroundColor Green
