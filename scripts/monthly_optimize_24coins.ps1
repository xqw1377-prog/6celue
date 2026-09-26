param(
    [string]$ReportDir = "",
    [switch]$SkipDataSync
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

if ([string]::IsNullOrWhiteSpace($ReportDir)) {
    $ts = Get-Date -Format "yyyyMMdd_HHmmss"
    $ReportDir = Join-Path $repoRoot "docs\baselines\monthly_optimize"
}
New-Item -ItemType Directory -Path $ReportDir -Force | Out-Null

Write-Host "==" -ForegroundColor Cyan
Write-Host "  V5 月度24币全量回跑 + 权重优化"
Write-Host "  (含BTC, 用于策略调优)"
Write-Host "==" -ForegroundColor Cyan

if (-not $SkipDataSync) {
    Write-Host "[1/5] 全量数据同步..."
    python scripts/sync_backtest_data_daily.py --interval 3m --years 4 --min-fresh-hours 6 --out "$ReportDir/data_sync.json"
}

Write-Host "[2/5] 24币全量回跑..."
$outJson = "$ReportDir\backtest_all24.json"
python run_v5.py --skip-sync --json 2>&1 | Out-File -FilePath $outJson -Encoding UTF8

Write-Host "[3/5] 输出指标(含BTC基准)..."
python -c "
import json
d = json.load(open(r'$outJson', encoding='utf-8'))
coins = sorted(d.keys())
print(f'完成: {len(coins)} 币')
by_tier = {'A1-A2': [], 'B1-B2': [], 'C1-C2': []}
for c in coins:
    m = d[c]
    print(f'  {c:>6}: WR={m[\"wr\"]*100:>5.1f}% PF={m[\"pf\"]:>5.2f} Ann={m[\"ann_pct\"]:>7.1f}% DD={m[\"dd_pct\"]:>5.1f}% R/DD={m[\"r_dd\"]:>5.1f}')
"

Write-Host "[4/5] 月度权重分析..."
python -c "
import json
d = json.load(open(r'$outJson', encoding='utf-8'))
# 按R/DD排序, 前12币分配更高权重
coins = [(c, d[c]) for c in d if c != 'BTC' and d[c] is not None]
coins.sort(key=lambda x: x[1]['r_dd'], reverse=True)

print('月度排名 (按R/DD):')
for i, (c, m) in enumerate(coins, 1):
    print(f'  {i:>2}. {c:>6}: R/DD={m[\"r_dd\"]:>5.1f} WR={m[\"wr\"]*100:>5.1f}% Ann={m[\"ann_pct\"]:>7.1f}%')

print()
print('建议权重分配:')
top12 = coins[:12]
other = coins[12:]
total_score = sum(m['r_dd'] for _, m in coins)
for c, m in coins:
    weight = m['r_dd'] / total_score if total_score > 0 else 1/len(coins)
    print(f'  {c:>6}: {weight*100:>5.1f}% (R/DD={m[\"r_dd\"]})')
"

Write-Host "[5/5] 保存月度基准..."
$summary = @{
    generated_at = (Get-Date -Format "o")
    type = "monthly_full_run"
    coins = 24
    report = $outJson
} | ConvertTo-Json
$summary | Out-File -FilePath "$ReportDir\summary.json" -Encoding UTF8

Write-Host ""
Write-Host "[OK] 月度回跑完成" -ForegroundColor Green
