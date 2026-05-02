# 14-Coin Offline Run + Execution Notes (TAO/NEAR excluded)

This note captures the 14-coin candidate set, offline backtest summaries, and the omega tuning knobs to apply consistently in live.

## Candidate set (14)

HYPE, ENA, LINK, AAVE, DOGE, ADA, XMR, SUI, FET, ORDI, SOL, ETH, XRP, LTC

## Offline run settings (reference)

- `VPE_DECISION_ENABLE=1`
- `VPE_DYNAMIC_THRESH_ENABLE=1`
- `VPE_DYNAMIC_TREND_PCTL=90`
- `VPE_VACUUM_ENABLE=0`
- `VPE_RECHECK_ENABLE=0` (stable baseline; recheck is experimental and currently not used for live pool decisions)
- Omega gate: `omega_range` from per-coin strategy config (baseline)

## Results (baseline omega=1.0)

| Coin | ann% | DD% | PF | WR% | MaxCL |
|---:|---:|---:|---:|---:|---:|
| XMR | 391.0 | 6.8 | 9.31 | 77.7 | 4 |
| SUI | 301.0 | 8.5 | 10.82 | 75.7 | 4 |
| FET | 396.7 | 6.8 | 8.61 | 78.1 | 4 |
| ORDI | 425.7 | 10.0 | 8.55 | 79.2 | 4 |
| SOL | 76.0 | 5.2 | 9.61 | 77.3 | 3 |
| ETH | 83.5 | 5.2 | 10.11 | 76.4 | 3 |
| XRP | 246.6 | 6.5 | 8.33 | 77.2 | 4 |
| LTC | 200.2 | 5.1 | 7.04 | 80.1 | 3 |

## Omega tuning decisions (per coin)

These are the current best picks found in your omega sweep (reference vs tuned):

| Coin | Best omega setting | Notes |
|---:|---:|---|
| BTC | low_mult=0.66, high_mult=1.35 | signal=47,561; DD=7.4%; PF=5.33; WR=74.6% |
| AAVE | omega=0.90 | DD improves vs omega=1.0 while PF stays comparable |
| DOGE | omega=0.95 | Holds DD while improving PF vs 1.0 |
| HYPE | omega=1.0 | Already near reference optimum |
| ENA | omega=1.0 | PF uplift vs reference |
| LINK | omega=1.0 | Keeps DD and PF near reference |
| ADA | omega=1.0 | Stable across 1.0/0.95/0.90 |
| NEAR | excluded | Current offline DD can run higher under VPE decision (and trade density is very high); also had live ZERO_LIQUIDATION force-close incidents |
| TAO | excluded | Offline metrics can look strong, but live has seen ZERO_LIQUIDATION force-close / force_flatten behavior; keep out of the 14-coin stable pool |

## Live application (omega multipliers via env)

`engine/trader.py` supports per-coin omega multipliers via env:

- `V5_OMEGA_LOW_MULT_<COIN>` and `V5_OMEGA_HIGH_MULT_<COIN>` (for asymmetric tuning)
- `V5_OMEGA_MULT_<COIN>` (sets both low/high to the same scalar)

Example (PowerShell):

```powershell
$env:V5_OMEGA_LOW_MULT_BTC="0.66"
$env:V5_OMEGA_HIGH_MULT_BTC="1.35"
$env:V5_OMEGA_MULT_AAVE="0.90"
$env:V5_OMEGA_MULT_DOGE="0.95"
$env:VPE_RECHECK_ENABLE="0"
```

## Live run (restrict symbols to 14)

Recommended to run live with an explicit symbol list (so TAO/NEAR are not subscribed/processed):

```powershell
python main_v5.py --live --symbols HYPEUSDT ENAUSDT LINKUSDT AAVEUSDT DOGEUSDT ADAUSDT XMRUSDT SUIUSDT FETUSDT ORDIUSDT SOLUSDT ETHUSDT XRPUSDT LTCUSDT
```
