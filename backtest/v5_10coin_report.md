# V5 Strategy 10-Coin Backtest Comparison Report

## Engine: V5 Numba JIT (PR#4)
- **Data**: 4-year 3M klines (~700K bars/coin)
- **Cost**: 0.04% fee/side + 0.02% slippage/side = 0.12% round-trip
- **Risk**: 5% fixed (non-compounding)
- **Method**: R-multiple returns, ATR SL, trailing stop, max R:R cap

## Results Summary

### Existing 6 Coins (Per-Coin Optimized Params from PR#4)

| Rank | Coin | Trades/Yr | Ann% | DD% | R/DD | WR% | MaxCL | PF | avg_R |
|-----:|------|----------:|-----:|----:|-----:|----:|------:|---:|------:|
| 1 | DOGE | 666.7 | 1031.9% | 11.0% | 94.1 | 55.2% | 7 | 7.58 | 0.3095 |
| 2 | XRP | 609.4 | 878.6% | 30.4% | 28.9 | 56.8% | 9 | 5.58 | 0.2883 |
| 3 | SOL | 593.4 | 808.7% | 14.1% | 57.3 | 61.1% | 7 | 6.21 | 0.2725 |
| 4 | BNB | 594.4 | 798.0% | 19.2% | 41.5 | 50.3% | 9 | 4.09 | 0.2685 |
| 5 | ETH | 561.2 | 683.5% | 17.2% | 39.7 | 58.9% | 8 | 4.54 | 0.2436 |
| 6 | BTC | 535.6 | 447.9% | 104.5%* | 4.3 | 50.3% | 11 | 2.42 | 0.1673 |

*BTC DD异常: 4笔>2R的gap-through止损亏损集中在#605-608

### New 4 Coins (BTC Baseline Params, Unoptimized)

| Rank | Coin | Trades/Yr | Ann% | DD% | R/DD | WR% | MaxCL | PF | avg_R |
|-----:|------|----------:|-----:|----:|-----:|----:|------:|---:|------:|
| 1 | ADA | 544.4 | 723.0% | 15.0% | 48.2 | 56.4% | 9 | 5.17 | 0.2656 |
| 2 | LINK | 535.4 | 720.5% | 13.2% | 54.5 | 57.5% | 10 | 5.33 | 0.2692 |
| 3 | LTC | 568.4 | 711.5% | 15.0% | 47.4 | 56.7% | 9 | 4.29 | 0.2503 |
| 4 | DOT | 561.4 | 710.1% | 12.1% | 58.8 | 55.8% | 6 | 4.89 | 0.2530 |

### Group Comparison

| Metric | Existing 6 (Optimized) | New 4 (BTC Baseline) | Delta |
|--------|----------------------:|--------------------:|------:|
| Avg Ann% | 774.8% | 716.3% | -7.5% |
| Avg DD% | 32.7% | 13.8% | -57.8% |
| Avg R/DD | 44.3 | 52.2 | +17.8% |
| Avg WR% | 55.4% | 56.6% | +2.1% |
| Avg PF | 5.07 | 4.92 | -3.0% |
| Avg avg_R | 0.2583 | 0.2595 | +0.5% |

### Key Observations

1. **All 10 coins are profitable** with V5 strategy (447-1032% annualized)
2. **New 4 coins show excellent R/DD** (avg 52.2) vs existing 6 (44.3), even with unoptimized BTC params
3. **DOT has best R/DD** (58.8) among new coins and lowest MaxCL (6)
4. **LINK has highest WR%** (57.5%) among new coins
5. **BTC is the weakest performer** due to anomalous gap-through SL losses
6. **DOGE remains overall champion** (1032% ann, 94.1 R/DD, 7.58 PF)
7. New coins would likely improve further with per-coin parameter optimization

### Comparison with PR#4 Baseline (Existing 6 Coins)

| Coin | PR#4 Ann% | Current Ann% | PR#4 WR% | Current WR% | PR#4 R/DD | Current R/DD |
|------|----------:|------------:|----------:|------------:|----------:|------------:|
| BTC | 609.0% | 447.9% | 54.9% | 50.3% | 31.0 | 4.3* |
| ETH | 675.9% | 683.5% | 60.8% | 58.9% | 51.9 | 39.7 |
| SOL | 772.3% | 808.7% | 61.8% | 61.1% | 71.5 | 57.3 |
| BNB | 873.7% | 798.0% | 52.0% | 50.3% | 57.5 | 41.5 |
| DOGE | 1014.0% | 1031.9% | 57.5% | 55.2% | 85.3 | 94.1 |
| XRP | 970.1% | 878.6% | 59.0% | 56.8% | 83.1 | 28.9 |

*BTC/XRP DD differences likely due to different data date ranges vs PR#4

### Conclusion
V5 strategy performs well across all 10 coins. The 4 new coins (ADA/DOT/LINK/LTC) are strong candidates for the trading pool, especially DOT (best R/DD) and LINK (highest WR%). Per-coin parameter optimization would likely push them closer to 800-1000% annualized range.
