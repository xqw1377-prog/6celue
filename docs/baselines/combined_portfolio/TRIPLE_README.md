# HTF triple-engine combined portfolio baseline

This directory now holds **two different engines**:

| File | Engine | Do not confuse with |
|------|--------|---------------------|
| `latest.json` | **strategy_chain** archive (MR-heavy live replay) | this triple-engine run |
| `latest_triple.json` | **HTF triple-engine** (RegimeRouter + V4LiveTrader MR + TrendContinuationEngine) | `latest.json` |
| `triple_engine_20260822.json` | timestamped copy of the triple-engine report | — |

`latest.json` was **not** overwritten. It remains the strategy_chain 30-day archive (`executed_opens=6281`, `realized_pnl_usd_total=-1320.12`).

## What ran

- Runner: `scripts/validation/combined_portfolio_triple_engine.py`
- Path: same bar loop as `engine.backtest.bt_triple_engine` (router classify, MR only when `mr_allowed`, TREND seed when `trend_allowed` + HTF continuation FSM).
- HYPE ADX-hold exit fix is in `V4LiveTrader._maybe_trend_native_exit` (`htf_strong_adx_veto` + 4H EMA still aligned → do not leave STRONG).
- `bt_triple_engine` is per-coin; the runner is a thin **time-walk portfolio wrapper**: one shared BTC observer, `PortfolioOpenGate` 7/4 across symbols, reject reasons recorded. PnL is the engine’s R, not invented USD.

## Window / universe / constraints

- Requested: `2026-07-23T00:00:00+00:00` → `2026-08-22T00:00:00+00:00` exclusive (720h). Dates are pinned (no `datetime.now()`).
- Data actually ends `2026-08-21T16:00:00+00:00` (712h span). All 24 `default_symbols_usdt(only_with_config=True)` loaded; none dropped.
- max concurrent 7, max same direction 4, `OPEN_ALLOW_TIERS=SAB`.
- Funding: 8h × 0.01% applied on close via `funding_r_penalty` (triple path has no native funding loop).
- Cost: per-coin golden `cost_per_side`.
- Warmup: 1600 HTF bars, indicator-only (opens aborted before the window; book starts flat).

## Re-run

```powershell
C:\Python314\python.exe scripts\validation\combined_portfolio_triple_engine.py `
  --start 2026-07-23T00:00:00+00:00 `
  --end 2026-08-22T00:00:00+00:00 `
  --out docs/baselines/combined_portfolio/triple_engine_20260822.json
```

Copy the JSON to `latest_triple.json` if you want that pointer updated. Never point this runner at `latest.json`.
