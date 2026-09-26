# TREND-chain post-fix diagnostic (2026-08-22 CST)

Code landed; live not restarted. `V5_HTF_WARMUP_BARS=1600`. Triple-engine uses auto BTC observer (not pinned FLAT).

## Last 3d 2026-08-19..08-22 (5 coins)

| Coin | TREND n (before → after) | TREND R (before → after) | avg hold 3m (before → after) | MR n / R after |
|------|--------------------------|--------------------------|------------------------------|----------------|
| BTC | 20 → **0** | -8.00 → 0 | 4.0 → — | 6 / -0.84 |
| ETH | 17 → **0** | -6.47 → 0 | 2.6 → — | 4 / +0.86 |
| SOL | 16 → **0** | -4.74 → 0 | 1.8 → — | 9 / -0.74 |
| HYPE | 11 → **0** | -2.65 → 0 | 2.2 → — | 7 / +0.44 |
| ENA | 15 → **0** | -2.25 → 0 | 2.6 → — | 7 / -0.66 |

Before last-3d TREND sum ≈ **-24.1R**. After: **0 TREND trades**, no -24R churn.

## ETH 2026-06-01..08-21

| | TREND n | TREND R | TREND hold | MR n | MR R | MR wr |
|--|---------|---------|------------|------|------|-------|
| Before (full 06-01..08-22 report) | many | -55.9 | 2.7–3.4 | 84 | +15.92 | 73.8% |
| After | **1** | **-0.19** | **18.0** | 62 | **+14.39** | 79.0% |

TREND count dropped sharply; hold bars rose; MR stay roughly the same world.


## HTF calibrate (same day, after threshold pass)

Live still not restarted. No commit.

Last-3d TREND (before this calibrate → after):

| Coin | n | total R | avg hold 3m | exit |
|------|---|---------|-------------|------|
| BTC | 0 → **1** | 0 → **+1.99** | — → **963** | EOD_MARK (still STRONG) |
| ETH | 0 → **1** | 0 → **+1.70** | — → **963** | EOD_MARK |
| SOL | 0 → **1** | 0 → **+1.76** | — → **960** | EOD_MARK |
| HYPE | 0 → **1** | 0 → **+0.00** | — → **34** | CLOSE_TREND_INVALIDATE |
| ENA | 0 → **1** | 0 → **+9.82** | — → **946** | EOD_MARK |

Last-3d TREND sum **+15.3R** (was **-24.1R** pre-chain-fix, then **0** after over-tight HTF). MR 4H counts unchanged vs prior postfix (BTC 6 / ETH 4 / SOL 9 / HYPE 7 / ENA 7).

ETH 2026-06-01..08-21 TREND: **7** trades, **+2.43R**, avg hold **212** (6 invalidate + 1 EOD). MR 60 / **+15.06R** / 81.7% — not a return to dozens of 3m losers.
