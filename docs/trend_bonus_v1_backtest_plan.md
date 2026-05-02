# Trend Bonus V1 Backtest Plan

## Purpose

This document defines the minimum safe next step after `docs/trend_bonus_v1_design.md`.

The goal is to validate Trend Bonus V1 offline without modifying the current production trading chain.

---

## Safety Rules

### Hard Rule

Do not modify any production-path files for this stage, including but not limited to:

- `main_v5.py`
- `engine/trader.py`
- live config JSON used by current production flow

### Allowed Assets for This Stage

- offline-only backtest scripts
- docs
- result summaries
- pilot reports

---

## Existing Reusable Components

### Primary Backtest Engine

Use `engine/backtest.py` as the main reusable base for:

- `precompute(df)`
- `bt_v4(...)`
- `calc_metrics(...)`

Important observations:

- `precompute(df)` already computes `h_max_4h` and `l_min_4h`
- `precompute(df)` already exposes `adx`
- `precompute(df)` already exposes `vol_ratio`
- signal/exit vocabulary is already close to current live semantics

### Closest Reversal Reference

Use `run_btc_reversal_backtest.py` as the strongest reference for:

- current `h_max_4h / l_min_4h` channel semantics
- no-lookahead signal timing
- parameter loading from strategy JSON
- metric printing style

### Existing Trend Reference

Use `run_pure_trend_backtest.py` only as a secondary structural reference.

It is useful for:

- comparing alternative trend-style assumptions
- reviewing output organization

It is not the authoritative source for Trend Bonus V1 channel semantics.

---

## Pilot Symbols

### Phase 1 Pilot Set

- `BTC`
- `BNB`
- `DOGE`

### Optional Control Symbol

- `LINK` or `AVAX`

### Reasoning

- `BTC`: clean macro trend benchmark
- `BNB`: relatively stable structure case
- `DOGE`: strong breakout / explosive trend behavior
- `LINK` / `AVAX`: useful control against more mean-reverting periods

---

## Backtest Objective Structure

Trend Bonus V1 must be tested in two views.

### View A: Full Sample

Objective:

- confirm the new logic does not materially damage the baseline profile

Track at least:

- `n_trades`
- `wr`
- `pf`
- `ann_pct`
- `dd_pct`
- `r_dd`
- `max_cl`

### View B: Strong Trend Slice

Objective:

- confirm the new logic improves one-sided trend participation

Slice definition:

- only bars / entries that occur under `TREND_STRONG_LONG` or `TREND_STRONG_SHORT`

Track at least:

- `n_trades`
- `wr`
- `pf`
- `ann_pct`
- `dd_pct`
- `r_dd`
- `max_cl`
- trend-side trade count share

---

## Validation Comparison Matrix

For each pilot symbol, compare at minimum these two variants.

### Baseline

Current reversal-only logic:

- current channel edge semantics
- current JSON signal thresholds
- current exit engine

### Candidate

Trend Bonus V1 offline candidate:

- current reversal logic preserved outside strong trend regime
- `TREND_STRONG` enables trend breakout eligibility
- first-entry-only trend policy
- same exit engine reused

---

## Minimum Mathematical Inputs

Trend Bonus V1 candidate must use these inputs exactly as defined in the design doc.

### Channel Edges

- `upper_channel = h_max_4h`
- `lower_channel = l_min_4h`

### Adhesion

- `touchU = (h_max_4h - close) / ATR_live`
- `touchL = (close - l_min_4h) / ATR_live`

### Regime Thresholds

- `ADX_ENTER = 25`
- `ADX_EXIT = 20`
- `TOUCH_EPS = 0.35`
- `TOUCH_M = 8`
- `TOUCH_K = 5`
- `BIAS_ENTER = 0.02`
- `BIAS_EXIT = 0.01`

### Breakout Thresholds

- `BREAK_BPS = 0.001`
- `PULLBACK_BPS = 0.0005`
- `vol_trend_min = 0.9`

---

## Execution Timing Requirements

The candidate implementation must preserve a no-lookahead bar flow.

### Long Breakout

At bar `i`:

- breakout: `close_i > h_max_4h_i * (1 + BREAK_BPS)`
- confirm: `low_i >= h_max_4h_i * (1 - PULLBACK_BPS)`
- entry: `open_(i+1)`

### Short Breakout

At bar `i`:

- breakout: `close_i < l_min_4h_i * (1 - BREAK_BPS)`
- confirm: `high_i <= l_min_4h_i * (1 + PULLBACK_BPS)`
- entry: `open_(i+1)`

This stage must not push entry timing to `i+2`.

---

## Regime Logic Requirements

### `TREND_STRONG_LONG`

Require:

- BTC master direction equivalent is long in offline approximation
- `adx >= ADX_ENTER`
- `ema50 > ema200`
- `touchU_count >= TOUCH_K` within `TOUCH_M`
- optional strengthening: `bias >= BIAS_ENTER`

### `TREND_STRONG_SHORT`

Require:

- BTC master direction equivalent is short in offline approximation
- `adx >= ADX_ENTER`
- `ema50 < ema200`
- `touchL_count >= TOUCH_K` within `TOUCH_M`
- optional strengthening: `bias >= BIAS_ENTER`

### Exit

Exit trend regime if any holds:

- `adx <= ADX_EXIT`
- EMA ordering breaks
- optional: `bias <= BIAS_EXIT`

---

## Offline Approximation Note

Because this stage is offline-only, BTC master can be approximated in backtest using the same BTC-side directional proxy that is consistent with the design.

But the implementation report must clearly state:

- what BTC direction proxy was used
- whether it is exact or approximate relative to live
- whether results depend heavily on this proxy

This is required to avoid false confidence.

---

## Trend Entry Policy

Trend Bonus V1 must remain conservative.

### Allowed

- first eligible trend-following entry only
- one position per symbol at a time
- same exit engine as baseline

### Forbidden

- pyramiding
- repeated same-symbol trend stacking
- separate trend-specific live risk model
- production-path integration

---

## Deliverables for This Stage

### Deliverable 1

A single offline backtest entry that can run at least:

- `BTC`
- `BNB`
- `DOGE`

and print comparable metrics for:

- baseline reversal-only
- Trend Bonus V1 candidate

### Deliverable 2

A result summary file or markdown report containing:

- full-sample comparison table
- strong-trend-slice comparison table
- notes on trade count changes
- notes on max consecutive loss changes
- notes on obvious failure modes

### Deliverable 3

A recommendation section with one of:

- reject
- revise thresholds
- approve for gray-release design

---

## Acceptance Gate

Trend Bonus V1 may proceed beyond offline stage only if:

- full-sample degradation is limited and acceptable
- strong-trend-slice uplift is clear
- `max_cl` does not regress materially
- result interpretation is explainable by observable fields

If these conditions are not met, the candidate must not move toward live gray release.

---

## Recommended Implementation Order

### Step 1

Build a minimal offline candidate by reusing:

- `engine/backtest.precompute`
- `engine/backtest.calc_metrics`
- parameter loading pattern from `run_btc_reversal_backtest.py`

### Step 2

Implement regime tagging only.

Do not implement live integration.

### Step 3

Implement trend breakout candidate entries with:

- current channel edge semantics
- same-bar confirmation
- next-bar open entry

### Step 4

Run pilot symbols and compare baseline vs candidate.

### Step 5

Write the result summary before any code expansion.

---

## Final Decision for This Stage

This stage is complete only when there is a reproducible offline comparison for `BTC / BNB / DOGE` and a written recommendation.

Until then:

- production remains frozen
- no live-path complexity may be added
