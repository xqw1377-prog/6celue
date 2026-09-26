# TREND-chain rules (2026-08-22)

These replace the 3m-scalp TREND path. MR 4H core (edge / omega / MR trail / max_rr / cost) is unchanged.

## Detection (router)

Large trend is **not** 3m `|EMA50-EMA200|/ATR` (~10h). STRONG_UP / STRONG_DOWN requires completed **4H HH/HL or 4H EMA slope**, plus a **same-direction HTF return**: 72h **or** 48h **or** 24h ≥ `V5_REGIME_HTF_RET` (default 4%). A single mixed 4H bar can be skipped if the prior completed pair is still HHHL/LHLL.

**ADX is a veto only**: ADX < `V5_REGIME_ADX_STRONG_MIN` (default **18**) cannot be STRONG, unless |72h| or |48h| return is already ≥ 8% (3m ADX lags a grind). ADX ≥ `V5_REGIME_ADX_RANGE_MAX` (30) cannot be RANGE. Score cannot promote TRANSITION or RANGE to STRONG, and **cannot demote** confirmed HTF STRONG (BTC conflict still can). Permission matrix stays RANGE→MR only, STRONG→TREND only, TRANSITION→neither. Missing decision stays fail-closed.

## BTC observer

BTC is an observer even when it is not in the 23-coin trade list. Live warms and streams BTCUSDT 3m klines into `engine/live/btc_observer.py`, which updates 4H/1D `btc_bias`. Triple-engine backtest no longer pins `FLAT` when BTC data can be loaded.

## Trigger

At most **one TREND open per STRONG residency**. Leaving STRONG (or a flip) starts a new residency; a 16-bar cooldown cannot re-open while still STRONG. An omega reject **does not** spend the residency. Pullback/continuation uses **4H EMA20/50 and 4H ATR**, not 0.4ATR / 24 bars of 3m noise. Altcoins need BTC bias in the same direction. `V5_TREND_MIN_OMEGA` stays fail-closed (no fake 2.0).

## Exit

TREND positions do **not** use the MR ladder / trail / max_rr / MR max_hold. Primary exit is **leave STRONG** (RANGE / TRANSITION / flip) or **4H structure break** (HHHL↔LHLL). `breakout_lost` is off unless `V5_TREND_BREAKOUT_LOST_ATR` is set. `V5_TREND_MAX_HOLD_BARS=0` means unlimited TREND hold (does not inherit MR max_hold). Initial continuation stop remains a disaster hard-stop.
