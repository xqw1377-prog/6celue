param(
    [switch]$UseLLM,
    [switch]$RunOptimize,
    [string]$OptimizeScope = "chain",
    [int]$OptimizeIters = 200,
    [switch]$OptimizeSync
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)

$argsList = @("scripts/run_strategy_chain_daily_pipeline.py")
if ($UseLLM) { $argsList += "--use-llm" }
if ($RunOptimize) { $argsList += "--run-optimize"; $argsList += "--optimize-scope"; $argsList += $OptimizeScope; $argsList += "--optimize-iters"; $argsList += "$OptimizeIters" }
if ($OptimizeSync) { $argsList += "--optimize-sync" }

Write-Host "[StrategyChainDailyPipeline] python $($argsList -join ' ')" -ForegroundColor Cyan
python @argsList
exit $LASTEXITCODE
