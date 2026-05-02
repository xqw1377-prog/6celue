# Trend Bonus V1 Design

## Goal

Add an offline-only trend bonus design on top of the existing V5 Live Stable system.

This document is intentionally scoped to:

- preserve the current production reversal engine
- avoid touching the live trading main path
- define a regime-switch + trend-breakout design that can be backtested safely
- ensure all formulas match the current implementation vocabulary and data path

This is a design and validation spec only.
It is not a live rollout plan.

---

## Safety Boundaries

### Production Freeze

The current production chain remains unchanged:

- BTC master remains the only direction arbiter
- Alpha Override remains advisory only
- Direction Fuse remains active as currently implemented
- GRM continues to adjust only sizing / leverage
- the current mean-reversion engine remains the only production signal source

### Explicit Non-Goals for V1

Trend Bonus V1 does not include:

- live production activation
- trend pyramiding / add-on entries
- repeated same-symbol opens
- separate trend-specific exit engine
- new high-timeframe ADX aggregation in the live main chain

---

## Core Principle

Trend Bonus V1 does not replace the reversal engine.

It adds a second offline-only signal family:

- Mean Reversion = base income
- Trend Breakout = bonus income
- Regime Switch = decides which signal family is eligible

Direction control remains unchanged:

- direction is still decided only by BTC master
- regime only decides signal style within the already-allowed direction

---

## Current Strategy Vocabulary Alignment

To avoid implementation drift, the document uses the current system's real channel definitions.

### Channel Naming

Replace any informal references to "4H upper/lower band" with:

- `4H upper channel edge = h_max_4h`
- `4H lower channel edge = l_min_4h`

Reason:

The current live system does not use Bollinger upper/lower bands for entry.
It uses rolling channel extremes derived from recent bars.
Therefore Trend Bonus V1 breakout logic must use:

- `h_max_4h`
- `l_min_4h`

so that backtest and live semantics stay aligned.

---

## Timeframe and Indicator Scope

### Execution Timeframe

- signal decision is still bar-based on the current execution flow
- entry timing must follow the current no-lookahead convention

### ADX Scope for V1

V1 uses the current live ADX implementation as-is.

This means:

- `ADX_live` refers to the currently available live ADX value
- in the present implementation this is the existing recursive ADX on the live path
- V1 treats the threshold as an empirical parameter, not as a strict 4H ADX claim

V2 may later introduce aggregated higher-timeframe ADX using the existing cached bar infrastructure.
That is out of scope for V1.

---

## Regime Definition

### Regime States

- `RANGE`
- `TREND_STRONG_LONG`
- `TREND_STRONG_SHORT`

### Master Preconditions

A trend regime is only valid if:

- `master_ready = true`
- `master_dir in {MASTER_LONG, MASTER_SHORT}`

If master is not ready, Trend Bonus V1 must not activate.

---

## Mathematical Definitions

### Channel Edges

- `upper_channel_i = h_max_4h_i`
- `lower_channel_i = l_min_4h_i`

### ATR-Normalized Channel Adhesion

The adhesion threshold must be dimensionally defined in ATR units.

#### Upper-edge adhesion

`touchU_i = (h_max_4h_i - close_i) / ATR_live_i`

A bar counts as "sticking to the upper edge" if:

`touchU_i <= TOUCH_EPS`

#### Lower-edge adhesion

`touchL_i = (close_i - l_min_4h_i) / ATR_live_i`

A bar counts as "sticking to the lower edge" if:

`touchL_i <= TOUCH_EPS`

### Suggested Parameters

- `TOUCH_EPS = 0.35`
- `TOUCH_M = 8`
- `TOUCH_K = 5`

Interpretation:

Within the most recent `TOUCH_M` bars, at least `TOUCH_K` bars must satisfy the adhesion condition.

### Bias

Bias remains an optional strengthening feature, not the direction arbiter.

`bias_i = abs(close_i - ema200_i) / ema200_i`

Suggested thresholds:

- `BIAS_ENTER = 0.02`
- `BIAS_EXIT = 0.01`

### ADX Thresholds

Suggested thresholds for V1:

- `ADX_ENTER = 25`
- `ADX_EXIT = 20`

### Breakout Threshold

`BREAK_BPS = 0.001`

This corresponds to 10 basis points.

### Pullback / Confirmation Threshold

`PULLBACK_BPS = 0.0005`

This corresponds to 5 basis points.

### Trend Volume Lower Bound

Trend breakout requires non-shrinking volume.

Suggested parameter:

- `vol_trend_min = 0.9`

Trend breakout volume condition becomes:

- `vol_ratio_i >= vol_trend_min`
- `vol_ratio_i <= volume_ratio_max`

This preserves the current upper-bound rejection for noisy / abnormal spikes while avoiding low-quality no-volume breakouts.

---

## Regime Entry / Exit Logic

### Enter `TREND_STRONG_LONG`

All of the following should hold:

- `master_ready = true`
- `master_dir = MASTER_LONG`
- `ADX_live >= ADX_ENTER`
- long-side EMA alignment is valid
- `touchU_count over last TOUCH_M bars >= TOUCH_K`
- optional strengthening: `bias >= BIAS_ENTER`

### Enter `TREND_STRONG_SHORT`

All of the following should hold:

- `master_ready = true`
- `master_dir = MASTER_SHORT`
- `ADX_live >= ADX_ENTER`
- short-side EMA alignment is valid
- `touchL_count over last TOUCH_M bars >= TOUCH_K`
- optional strengthening: `bias >= BIAS_ENTER`

### Exit Strong Trend Regime

Any of the following is sufficient to exit:

- `ADX_live <= ADX_EXIT`
- EMA alignment is broken
- optional weakening: `bias <= BIAS_EXIT`

This creates hysteresis and avoids rapid regime flip-flopping.

---

## EMA Alignment

V1 should keep EMA alignment simple and implementation-friendly.

### Long Trend Alignment

Minimum required alignment:

- `ema50 > ema200`

### Short Trend Alignment

Minimum required alignment:

- `ema50 < ema200`

If the backtest stack later exposes stable higher-timeframe EMA stacks cheaply, V2 may tighten this into multi-EMA ordering.
That is not required for V1.

---

## Signal Arbitration

At any decision point, only one effective candidate signal may survive.

### In `RANGE`

Only mean-reversion is active:

- upper edge touch -> reversal SHORT candidate
- lower edge touch -> reversal LONG candidate

Direction still must pass BTC master rules.

### In `TREND_STRONG_LONG`

- reversal SHORT may still be generated for diagnostics
- reversal SHORT must not be executable
- only LONG-side trend breakout is eligible

### In `TREND_STRONG_SHORT`

- reversal LONG may still be generated for diagnostics
- reversal LONG must not be executable
- only SHORT-side trend breakout is eligible

### Priority Rule

- in `TREND_STRONG`, trend breakout has priority
- outside `TREND_STRONG`, mean reversion has priority

This priority must be hard-coded to avoid signal-family conflict.

---

## Trend Breakout Signal Definition

### Long Breakout

At bar `i`, define:

#### Breakout condition

`close_i > h_max_4h_i * (1 + BREAK_BPS)`

#### Same-bar confirmation

`low_i >= h_max_4h_i * (1 - PULLBACK_BPS)`

#### Volume condition

- `vol_ratio_i >= vol_trend_min`
- `vol_ratio_i <= volume_ratio_max`

#### Entry timing

`entry = open_(i+1)`

This preserves a no-lookahead structure and avoids pushing entry to `i+2`.

### Short Breakout

At bar `i`, define:

#### Breakout condition

`close_i < l_min_4h_i * (1 - BREAK_BPS)`

#### Same-bar confirmation

`high_i <= l_min_4h_i * (1 + PULLBACK_BPS)`

#### Volume condition

- `vol_ratio_i >= vol_trend_min`
- `vol_ratio_i <= volume_ratio_max`

#### Entry timing

`entry = open_(i+1)`

---

## Position Policy for V1

Trend Bonus V1 is deliberately conservative.

### Allowed

- one first trend-following entry
- same exit engine reuse
- same GRM sizing path
- same Direction Fuse protection

### Not Allowed

- add-on entries
- pyramiding
- repeated same-symbol trend stacking
- extra state complexity in production path

---

## Exit Policy

V1 reuses the existing exit engine.

Trend entries should initially use the current machinery unchanged:

- ATR stop
- trailing stop
- max_rr
- max_hold
- cooldown

Rationale:

The current improvement target is entry quality in strong one-sided markets, not a full replacement of the exit stack.

---

## Fuse Policy

Trend Bonus V1 should initially share the current global directional fuse:

- `fail_long`
- `fail_short`

Reason:

- lower complexity
- any directional failure cluster should trigger protection regardless of signal family
- avoids premature over-segmentation of fuse logic

Splitting fuse counters by signal family is a possible V2 enhancement only.

---

## Required Observability Fields

Any later implementation must expose at least:

- `master_dir`
- `master_ready`
- `regime`
- `signal_type`
- `ADX_live`
- `ema50`
- `ema200`
- `touchU_count`
- `touchL_count`
- `bias`
- `direction_lock_hit`
- `direction_lock_reason`
- `fuse_state`
- `fail_long`
- `fail_short`
- `effective_omega_low`
- `effective_edge_thr`
- `fuse_remaining`

Without these fields, Trend Bonus V1 should not be considered safe to evaluate in live gray release.

---

## Backtest Validation Scope

Trend Bonus V1 must be validated in two separate slices.

### 1. Full Sample

The objective is defensive:

- overall WR must not be materially damaged
- PF must not materially degrade
- DD must remain controlled
- CL must not worsen in a way that breaks current risk expectations

### 2. Strong Trend Subsample

Using `regime = TREND_STRONG` slices, verify:

- annualized return improves
- return / drawdown improves
- reverse-direction loss clusters materially decrease
- one-sided trend participation improves versus the pure reversal baseline

Trend Bonus V1 is only valid if it helps in strong-trend slices without meaningfully damaging the full-sample baseline.

---

## Pilot Universe

Recommended first pilot set:

- `BTC`
- `BNB`
- `DOGE`

Optional control / comparison symbol:

- `LINK` or `AVAX`

Reason:

- BTC provides the cleanest macro trend reference
- BNB provides a relatively stable structure case
- DOGE provides explosive trend behavior and tests breakout capture value
- LINK / AVAX provide useful comparison against more mean-reverting structure

---

## Rollout Rule

Trend Bonus V1 may move beyond offline design only if all of the following are true:

- full-sample damage is acceptable
- strong-trend-slice uplift is statistically meaningful
- observability fields are implemented
- feature flag exists
- pilot rollout uses a small symbol set
- pilot rollout uses reduced risk sizing

Until then, V1 remains offline only.

---

## Final Decision

This document defines the only approved next-step direction:

- production remains frozen on the current V5 Live Stable chain
- Trend Bonus V1 proceeds only as an offline design and backtest spec
- no production code path should be modified until validation is complete
