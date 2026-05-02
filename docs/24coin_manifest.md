# 24-Coin Final Pool — Configuration Manifest

Generated: 2026-04-19

## Rules
- `main_v5.py` DEFAULT_SYMBOLS = 24 coins below
- `build_v5_trader()` prefers `{coin}_02_golden.json`, falls back to `{coin}02_golden.json`
- ADA / LTC / TRX permanently removed from active pool
- ETC / XLM included but rated B+ (lower priority)
- Money management, event logic, 1.5% linked stop-loss: **unchanged**

## Coin Table

| # | Coin | Loaded Config | Status | WR | CL | PF | DD% | Notes |
|---|------|--------------|--------|-----|----|----|-----|-------|
| 1 | BTC | `btc02_golden.json` | fully_optimized | 70.6% | 5 | 2.60 | 17.5% |  |
| 2 | ETH | `eth02_golden.json` | fully_optimized | 72.3% | 5 | 4.20 | 16.8% |  |
| 3 | SOL | `sol02_golden.json` | fully_optimized | 71.1% | 5 | 9.29 | 6.8% |  |
| 4 | BNB | `bnb02_golden.json` | fully_optimized | 71.9% | 5 | 3.20 | 20.2% |  |
| 5 | XRP | `xrp02_golden.json` | fully_optimized | 74.4% | 5 | 4.80 | 15.6% |  |
| 6 | DOGE | `doge02_golden.json` | fully_optimized | 73.9% | 5 | 4.80 | 14.1% |  |
| 7 | BCH | `bch02_golden.json` | fully_optimized | 74.6% | 5 | 5.00 | 11.1% |  |
| 8 | ETC | `etc_02_golden.json` | fully_optimized | 74.2% | 5 | 4.70 | 11.7% | B+ tier |
| 9 | XLM | `xlm_02_golden.json` | fully_optimized | 73.6% | 5 | 4.40 | 11.7% | B+ tier |
| 10 | DASH | `dash_02_golden.json` | fully_optimized | 75.8% | 5 | 5.20 | 11.1% |  |
| 11 | XMR | `xmr_02_golden.json` | fully_optimized | 76.6% | 5 | 4.70 | 12.3% |  |
| 12 | FET | `fet_02_golden.json` | fully_optimized | 77.7% | 4 | 7.10 | 6.8% |  |
| 13 | ATOM | `atom_02_golden.json` | fully_optimized | 74.5% | 5 | 5.00 | 12.7% |  |
| 14 | OP | `op_02_golden.json` | fully_optimized | 76.0% | 4 | 7.00 | 10.1% |  |
| 15 | ZEC | `zec_02_golden.json` | fully_optimized | 75.9% | 5 | 5.30 | 10.3% |  |
| 16 | WLD | `wld_02_golden.json` | fully_optimized | 75.8% | 5 | 7.20 | 11.2% |  |
| 17 | DOT | `dot_02_golden.json` | fully_optimized | 76.0% | 5 | 4.90 | 11.7% |  |
| 18 | SUI | `sui_02_golden.json` | fully_optimized | 75.7% | 5 | 5.80 | 9.2% |  |
| 19 | TAO | `tao_02_golden.json` | fully_optimized | 78.4% | 4 | 7.20 | 9.6% |  |
| 20 | AAVE | `aave_02_golden.json` | fully_optimized | 76.3% | 5 | 6.50 | 8.3% |  |
| 21 | ENJ | `enj_02_golden.json` | fully_optimized | 76.5% | 5 | 5.50 | 11.0% |  |
| 22 | AVAX | `avax_02_golden.json` | fully_optimized | 75.5% | 5 | 4.80 | 13.6% |  |
| 23 | NEAR | `near_02_golden.json` | fully_optimized | 76.0% | 5 | 6.00 | 15.3% |  |
| 24 | LINK | `link_02_golden.json` | fully_optimized | 75.5% | 4 | 5.40 | 12.7% |  |

## Removed Coins

| Coin | Reason |
|------|--------|
| ADA | Poor optimization results |
| LTC | Poor optimization results |
| TRX | No viable candidate found |
