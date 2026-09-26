# Coverage audit 2026-08-24 (Asia/Shanghai)

Audit clock: 2026-08-24 08:58:06 CST. Live PID 99592 started 08:44:44 CST, log live_20260824_084443.out.log.
Sources: state_live/state.json agents, orthogonal_state.json, orthogonal_shadow.jsonl last-per-symbol, data/sync_status.json (parquet), live warmup/poller log.
Did not read .env. Did not attach process memory (kline cache is in-process only).

## Clock facts
- Parquet 4y last_bar_at for all listed coins: 2026-08-23 22:54:00 CST (ts=1787496840000). Age vs audit ~10.07h. Daily sync skip_fresh at 00:00:06 CST.
- Completed 3m bar 1787532300000 = 2026-08-24 08:45:00 CST.
- Completed 3m bar 1787532120000 = 2026-08-24 08:42:00 CST.
- BTC quality last_btc_ts=1787532840000 = 2026-08-24 08:54:00 CST (READY, ready_completed_3m).
- shock.last_bar_ts / beta.last_btc_ts = 1787532660000 = 08:51:00 CST.
- Agent timestamp for all 23 trade coins: 08:58:01 CST (tick/price, not 3m event). bar_count 1505 (REST-ok 6) vs 1506 (REST-fail 17 trade coins).

## Coverage table (23 trade + BTC)

symbol | parquet_last_cst | warmup_3m | last_completed_event_cst | age_h | voter | rest_warmup | tail
---|---|---|---|---|---|---|---
AAVEUSDT | 2026-08-23 22:54 | REST last_ts=1787532300000 | 2026-08-24 08:45:00 (shadow) | 0.22 | YES NEUTRAL | OK | REST-healed
ADAUSDT | 2026-08-23 22:54 | REST last_ts=1787532300000 | 2026-08-24 08:45:00 (shadow) | 0.22 | YES NEUTRAL | OK | REST-healed
AVAXUSDT | 2026-08-23 22:54 | REST last_ts=1787532300000 | 2026-08-24 08:45:00 (shadow) | 0.22 | YES NEUTRAL | OK | REST-healed
BCHUSDT | 2026-08-23 22:54 | REST last_ts=1787532300000 (1h REST fail) | 2026-08-24 08:45:00 (shadow) | 0.22 | YES NEUTRAL | 3m OK | REST-healed
BNBUSDT | 2026-08-23 22:54 | REST last_ts=1787532300000 | 2026-08-24 08:45:00 (shadow) | 0.22 | YES NEUTRAL | OK | REST-healed
DOGEUSDT | 2026-08-23 22:54 | REST last_ts=1787532300000 | 2026-08-24 08:45:00 (shadow) | 0.22 | YES NEUTRAL | OK | REST-healed
ENAUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:42:00 (shadow) | 0.27 | YES NEUTRAL | FAIL | WS-jump + poller
ETHUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:42:00 (shadow) | 0.27 | YES UP | FAIL | WS-jump + poller
FETUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:42:00 (shadow) | 0.27 | YES UP | FAIL | WS-jump + poller
HYPEUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:42:00 (shadow) | 0.27 | YES UP | FAIL | WS-jump + poller
LINKUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:42:00 (shadow) | 0.27 | YES UP | FAIL | WS-jump + poller
LTCUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:42:00 (shadow) | 0.27 | YES NEUTRAL | FAIL | WS-jump + poller
NEARUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:42:00 (shadow) | 0.27 | YES UP | FAIL | WS-jump + poller
OPUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:42:00 (shadow) | 0.27 | YES UP | FAIL | WS-jump + poller
ORDIUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:42:00 (shadow) | 0.27 | YES UP | FAIL | WS-jump + poller
RENDERUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:42:00 (shadow) | 0.27 | YES UP | FAIL | WS-jump + poller
SOLUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:54:00 (shadow) | 0.07 | YES UP | FAIL | WS-jump + later bars
SUIUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:42:00 (shadow) | 0.27 | YES UP | FAIL | WS-jump + poller
TAOUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:42:00 (shadow) | 0.27 | YES UP | FAIL | WS-jump + poller
TIAUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:42:00 (shadow) | 0.27 | YES UP | FAIL | WS-jump + poller
WLDUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:48:00 (shadow) | 0.17 | YES UP | FAIL | WS-jump + later bars
XMRUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:42:00 (shadow) | 0.27 | YES DOWN | FAIL | WS-jump + poller
XRPUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:42:00 (shadow) | 0.27 | YES UP | FAIL | WS-jump + poller
BTCUSDT | 2026-08-23 22:54 | REST 3m EMPTY fail | 2026-08-24 08:54:00 (btc_quality) | 0.07 | excluded (BTC) | FAIL | WS-jump; quality READY on last bar only

Last-completed-event is last orthogonal_shadow bar_ts_ms (trade coins) or btc_quality.last_btc_ts (BTC). In-memory kline last_ms is not persisted; log proves warmup last_ms and WS gap.

## REST-fail 18: WS-healed vs still stale
REST-fail warmup (EMPTY): ENA FET ETH HYPE LINK LTC OP NEAR ORDI RENDER SOL SUI TIA WLD TAO XMR XRP BTC.

After warmup, at 08:47:50–08:47:56 log: each of those 17 trade coins + path WS gap last_ms=1787496840000 (parquet 22:54) expected=1787497020000 got=1787532120000 (08:42) gap_bars=195.

REST-ok 6 then dropped late WS 08:42 because last_ms already 08:45.

REST poller later: delivered=24 failed=0 at 08:47:57, 08:48:16, 08:51:20, 08:57:29. Intermittent timeouts (XRP AVAX LTC TIA). WS Fallback failed=23 at 08:49:47 and 08:53:31.

Verdict on the 18:
- Latest closed 3m TIP: WS/REST-poller healed (not still frozen on parquet 22:54).
- Overnight HOLE: not healed. 195 missing 3m bars remain. Series is parquet-through-22:54 plus a few live bars. HTF ret_4h/ret_8h are last-N closes by COUNT, so the overnight jump is inside the so-called 4h/8h window.
- Still-stale-series: YES. Tip-only-healed: YES.

## MarketBreadth voters
orthogonal_state.breadth at 08:58: n_votes=23, n_up=14, n_down=1, n_neutral=8, deteriorating=false, same_windows=0, deteriorate_windows=0, median_ret=0.024911, state=MIXED, SLOW CONFIRMED.
UNKNOWN excluded: 0. Stale excluded: 0. All 23 trade coins vote. BTC excluded by design.

## 19 NEUTRAL
Live now is 8 NEUTRAL, not 19. The 19-NEUTRAL figure is the last-night MIXED snapshot encoded in test_live_overnight_mixed_18up_classifier_trend_up (n_up=1 n_down=3 n_neutral=19 median_ret=-0.0046).
Current 8 NEUTRAL: AAVE ADA AVAX BCH BNB DOGE (REST-ok, |ret4h|~0.4–1.5%) plus ENA and LTC (REST-fail).
REST-ok 6 NEUTRAL are real small near-window on a REST-continuous tail.
REST-fail UP votes (ETH/HYPE/NEAR/TAO/SUI/…) include the 195-bar overnight jump. Those are not a clean 4h near-window.
Last-night 19 NEUTRAL on REST-fail coins, if computed off parquet ending 22:54, is a real evening 4h that is ~10h stale vs morning clock — stale-flat vs now, not a current morning near-window.

## Voter data lag (last completed 3m vs 08:58:06 CST)
Using shadow last bar_ts (23 voters):
- max age_h = 0.27 (08:42 cohort)
- median age_h = 0.27 (most REST-fail still last-shadowed at 08:42)
- min age_h = 0.07 (SOL 08:54)
BTC last completed 3m age_h = 0.07.
Series-gap lag for REST-fail is 195 bars = 9.75h hole, which is the coverage lag that matters.

## P0 verdict on current TREND_UP + ETH/HYPE/NEAR PASS
portfolio_regime_last: TREND_UP / TREND / LONG, reasons mixed_coin_trend_consensus_up + keep_trend_not_transition.
CoinTrend: 17 UP / 0 DOWN / 6 NONE / 0 UNKNOWN.
ETH/HYPE/NEAR (and RENDER/SOL/TAO/WLD) CurrentEntryGate PASS, entry_mode NORMAL_TREND.

P0 VIOLATION: YES.
Coverage incomplete (18/24 including BTC have 195-bar hole; voters not excluded). Matrix requires insufficient coverage → UNKNOWN/NONE. Upstream UNKNOWN must not PASS. keep_trend_not_transition flattened MIXED + CoinTrend majority UP into TREND_UP. 72h-driven CoinTrend on gapped HTF is not a valid TREND_UP driver. ETH/HYPE/NEAR PASS on that TREND_UP is unauthorized under the frozen matrix.

Live process still runs old code until a later restart (not done here).

## DATA-INTEGRITY P0 reason codes (event-time windows)

Last-bar-fresh is not window-complete. Required 3m continuity is an event-time
slice, not last-N=80/160. Unfilled holes do not pad. REST HTTP 200 is not filled.

| Code | Meaning |
|---|---|
| `BAR_GAP_IN_REQUIRED_WINDOW` | Per-symbol vote UNKNOWN: hole in [end_ts-4h, end_ts] or [end_ts-8h, end_ts] |
| `BREADTH_COVERAGE_INSUFFICIENT` | Valid-voter coverage too low → MarketBreadth/PortfolioRegime UNKNOWN, engine NONE, entry BLOCKED. Must not emit reduced TREND_UP |
| `STARTUP_WARMUP_INCOMPLETE` | Until BTC READY + 23-coin required windows + HTF warmup + same watermark + first persist of new rules → engine NONE. Disk leftover TREND_UP does not authorize opens |

Landed in code 2026-08-24. Live PID must be restarted to load this gate. This landing did not restart live.
