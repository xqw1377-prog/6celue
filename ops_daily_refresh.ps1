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
$outDir = Join-Path $repo "outputs\ops_runs\daily_$ts"
New-Item -ItemType Directory -Force -Path $outDir | Out-Null

$log = Join-Path $outDir "run.log"

$stateDir = Join-Path $repo "state_live"
$runEnvPath = Join-Path $stateDir "run_env.json"
$topN = 24
if ($env:V5_DAILY_ALLOWLIST_TOP_N) { try { $topN = [int]$env:V5_DAILY_ALLOWLIST_TOP_N } catch {} }
$pool = "AAVE,ADA,AVAX,BCH,BNB,DOGE,ENA,ETH,FET,HYPE,LINK,LTC,NEAR,OP,ORDI,RENDER,SOL,SUI,TAO,TIA,WLD,XMR,XRP"
if (Test-Path -LiteralPath $runEnvPath) {
    try {
        $re = Get-Content -LiteralPath $runEnvPath -Raw | ConvertFrom-Json
        $coins = @()
        foreach ($s in @($re.symbols)) {
            $sym = [string]$s
            if (-not $sym) { continue }
            if ($sym -eq "BTCUSDT") { continue }
            if (-not $sym.EndsWith("USDT")) { continue }
            $coins += $sym.Replace("USDT", "")
        }
        if ($coins.Count -gt 0) { $pool = ($coins -join ",") }
    } catch {}
}

& $python scripts\refresh_daily_allowlist.py --top-n $topN --pool $pool --lookback-days 0 --min-trades 0 --min-pnl -1e9 *>> $log

Write-Host ("[OK] daily refresh done: " + $outDir)
