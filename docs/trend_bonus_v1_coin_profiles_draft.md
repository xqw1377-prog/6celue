# Trend Bonus V1 Coin Profiles Draft

## Purpose

This document records the current offline-only candidate coin profiles for Trend Bonus V1 after localized validation on `BTC`, `XRP`, `DOGE`, and `BNB`.

It is a draft profile table only.
It does not authorize live rollout.

Executable offline source:

- `config/drafts/trend_bonus_v1_coin_profiles.json` is the execution-oriented draft mapping used by the offline runner

---

## Safety Boundary

This draft is constrained by the same rule set as the existing Trend Bonus V1 design documents:

- production V5 Live Stable main path remains frozen
- live strategy JSON used by the current production chain remains unchanged
- all parameters below are for offline validation and later gray-release design only
- each coin is treated as an independent candidate and must not be forced into a single shared final template

---

## Current Draft Decision

### Approve as Offline Candidate

- `BTC`
- `XRP`
- `DOGE`

### Pause for Now

- `BNB`

Reason:

- `BTC` and `XRP` now show reproducible uplift versus `MASTR` using `pullback`
- `DOGE` shows reproducible uplift versus `MASTR` using a separate `retest` profile with longer trend hold
- `BNB` has not shown a sufficiently clean or stable positive path in the same validation flow

---

## Coin Profile Table

| Coin | Trend Bonus Status | Entry Mode | Key Trend Logic | Draft Decision |
| --- | --- | --- | --- | --- |
| `BTC` | enabled (offline candidate) | `pullback` | trend-following main entry in `TREND_STRONG` | keep advancing |
| `XRP` | enabled (offline candidate) | `pullback` | trend-following main entry in `TREND_STRONG` | keep advancing |
| `DOGE` | enabled (offline candidate) | `retest` | conservative trend bonus, longer hold, more gap | keep advancing |
| `BNB` | paused | none | insufficient stable uplift so far | pause |

---

## BTC Draft Profile

### Rationale

`BTC` benefits from `pullback` because strong-trend participation improves without requiring repeated fresh breakout highs.

Two candidate variants are maintained for later gray-release design:

- `stable`: baseline candidate used as the default offline reference
- `aggressive`: slightly looser confirmation + reclaim, smaller gap constraint, lower bar position requirement

Both variants are required to keep the offline promotion gate pass:

- `ΔM→B ann_pct >= 0`
- `ΔM→B dd_pct <= 0.5`
- `trend_exec >= 20`

### BTC Stable Parameters

```text
entry-mode=pullback
confirm-bps=0.0003
retest-bps=0.0002
reclaim-bps=0.0004
vol-trend-min=0.8
vol-trend-max=8.0
min-gap-bars=80
trend-di=1
bar-pos-min=0.55
trend-max-hold=2160
break-bps=0.0
strict-rev-block=1
rev-fail-mode=safe
rev-fail-bars=3
rev-fail-atr=0.2
rev-fail-on-flip=1
rev-fail-needs-trend=1
```

Stable snapshot (4y full, draft-profile reproduction):

- `ΔM→B`: ann=+7.1%, dd=+0.0%, r/dd=+1.00, wr=+0.3%
- `TREND-ONLY`: ann=6.9%, dd=5.8%, r/dd=1.20, wr=75.0%, trades=60

Repro:

- `python run_trend_bonus_v1_backtest.py --draft-profile-file config/drafts/trend_bonus_v1_coin_profiles_btc_stable.json --coin BTC`

### BTC Aggressive Parameters

```text
entry-mode=pullback
confirm-bps=0.00015
retest-bps=0.0001
reclaim-bps=0.00025
vol-trend-min=0.6
vol-trend-max=8.0
min-gap-bars=0
trend-di=1
bar-pos-min=0.45
trend-max-hold=2160
break-bps=0.0
strict-rev-block=1
rev-fail-mode=safe
rev-fail-bars=3
rev-fail-atr=0.2
rev-fail-on-flip=1
rev-fail-needs-trend=1
```

Aggressive snapshot (4y full, draft-profile reproduction):

- `ΔM→B`: ann=+9.7%, dd=+0.0%, r/dd=+1.30, wr=+0.7%
- `TREND-ONLY`: ann=7.2%, dd=5.8%, r/dd=1.20, wr=73.8%, trades=61

Repro:

- `python run_trend_bonus_v1_backtest.py --draft-profile-file config/drafts/trend_bonus_v1_coin_profiles_btc_aggressive.json --coin BTC`

### Interpretation

- `stable` keeps a tighter confirmation stack and is preferred when prioritizing smoother behavior over trend entry density.
- `aggressive` increases trend signal density and slightly increases trend execution while keeping the offline gate pass, at the cost of lower trend-only win rate.

---

## XRP Draft Profile

### Rationale

`XRP` also benefits from `pullback`, but is more sensitive to trend holding time.

The key stabilization point remains:

- `trend-max-hold=2160`

The stronger local candidate found in current offline validation is:

- `pullback`
- stricter XRP-specific trend filter for robustness
- long trend hold preserved

Two candidate variants are maintained for later gray-release design:

- `stable`: baseline candidate used as the default offline reference
- `aggressive`: increases trend execution by loosening entry constraints while still keeping the offline gate pass

Both variants are required to keep the offline promotion gate pass:

- `ΔM→B ann_pct >= 0`
- `ΔM→B dd_pct <= 0.5`
- `trend_exec >= 20`

### XRP Stable Parameters

```text
entry-mode=pullback
adx-enter=30.0
bias-enter=0.03
touch-k=7
confirm-bps=0.0003
retest-bps=0.00025
reclaim-bps=0.0005
vol-trend-min=1.0
vol-trend-max=8.0
min-gap-bars=160
trend-di=1
bar-pos-min=0.60
trend-max-hold=2160
break-bps=0.0
strict-rev-block=1
rev-fail-mode=safe
rev-fail-bars=3
rev-fail-atr=0.2
rev-fail-on-flip=1
rev-fail-needs-trend=1
```

Stable snapshot (4y full, draft-profile reproduction):

Relative to `MASTR`, this path remains positive in offline validation and improves trend-slice quality while preserving a controlled full-sample profile.

Full-4y snapshot (draft-profile reproduction):

- `ΔM→B`: ann=+2.0%, dd=+0.0%, r/dd=+0.20, wr=-0.3%
- `TREND-ONLY`: ann=6.7%, dd=0.9%, r/dd=7.20, wr=75.9%, trades=29

Repro:

- `python run_trend_bonus_v1_backtest.py --draft-profile-file config/drafts/trend_bonus_v1_coin_profiles_xrp_stable.json --coin XRP`

### XRP Aggressive Parameters

```text
entry-mode=pullback
adx-enter=28.0
bias-enter=0.025
touch-k=6
confirm-bps=0.0002
retest-bps=0.0002
reclaim-bps=0.0004
vol-trend-min=0.9
vol-trend-max=8.0
min-gap-bars=80
trend-di=1
bar-pos-min=0.55
trend-max-hold=2160
break-bps=0.0
strict-rev-block=1
rev-fail-mode=safe
rev-fail-bars=3
rev-fail-atr=0.2
rev-fail-on-flip=1
rev-fail-needs-trend=1
```

Aggressive snapshot (4y full, draft-profile reproduction):

- `ΔM→B`: ann=+0.1%, dd=+0.0%, r/dd=+0.00, wr=-1.1%
- `TREND-ONLY`: ann=11.0%, dd=10.1%, r/dd=1.10, wr=65.4%, trades=78

Repro:

- `python run_trend_bonus_v1_backtest.py --draft-profile-file config/drafts/trend_bonus_v1_coin_profiles_xrp_aggressive.json --coin XRP`

---

## DOGE Draft Profile

### Rationale

`DOGE` should not use the same trend profile as `BTC` and `XRP`.

Current evidence suggests:

- `pullback` is not the preferred default for `DOGE`
- `retest` remains the better structural fit
- the key fix is a much longer trend hold, not re-tuning breakout / retest mechanics alone
- if trend hold is too short, trend trades are cut by the shared exit stack before the move fully develops
- the validated positive path uses a stricter DOGE-specific regime filter together with long hold

Two candidate variants are maintained for later gray-release design:

- `stable`: baseline candidate used as the default offline reference
- `aggressive`: increases trend execution by loosening retest constraints while keeping the offline gate pass

Both variants are required to keep the offline promotion gate pass:

- `ΔM→B ann_pct >= 0`
- `ΔM→B dd_pct <= 0.5`
- `trend_exec >= 20`

### DOGE Stable Parameters

```text
entry-mode=retest
break-bps=0.0005
adx-enter=35.0
bias-enter=0.04
touch-k=6
retest-window=24
retest-bps=0.0015
reclaim-bps=0.0003
vol-trend-min=1.0
vol-trend-max=8.0
min-gap-bars=160
trend-di=1
bar-pos-min=0.55
trend-max-hold=2160
strict-rev-block=1
rev-fail-mode=safe
rev-fail-bars=0
rev-fail-atr=0.0
rev-fail-on-flip=0
rev-fail-needs-trend=1
```

Stable snapshot (4y full, draft-profile reproduction):

Relative to `MASTR`, this path is now positive in offline validation with:

- `ΔM→B ann=+4.4%`
- `dd=+0.0%`
- `r/dd=+0.80`
- `wr=-0.2%`

Trend-only slice on the validated run:

- `ann=8.1%`
- `dd=3.8%`
- `r/dd=2.10`
- `wr=70.5%`
- `trades=44`

The main lesson is that `DOGE` trend bonus fails when `trend-max-hold` is too short, because the shared exit machinery closes trend trades before the one-sided move is fully captured.

Repro:

- `python run_trend_bonus_v1_backtest.py --draft-profile-file config/drafts/trend_bonus_v1_coin_profiles_doge_stable.json --coin DOGE`

### DOGE Aggressive Parameters

```text
entry-mode=retest
break-bps=0.0004
adx-enter=33.0
bias-enter=0.035
touch-k=5
confirm-bps=0.0004
retest-window=24
retest-bps=0.0012
reclaim-bps=0.00025
vol-trend-min=0.9
vol-trend-max=8.0
min-gap-bars=80
trend-di=1
bar-pos-min=0.50
trend-max-hold=2160
strict-rev-block=1
rev-fail-mode=safe
rev-fail-bars=0
rev-fail-atr=0.0
rev-fail-on-flip=0
rev-fail-needs-trend=1
```

Aggressive snapshot (4y full, draft-profile reproduction):

- `ΔM→B ann=+10.2%`
- `dd=+0.0%`
- `r/dd=+1.80`
- `wr=+0.3%`
- `trend_exec=104`

Trend-only slice:

- `ann=16.2%`
- `dd=5.6%`
- `r/dd=2.90`
- `wr=78.8%`
- `trades=104`

Repro:

- `python run_trend_bonus_v1_backtest.py --draft-profile-file config/drafts/trend_bonus_v1_coin_profiles_doge_aggressive.json --coin DOGE`

---

## BNB Draft Decision

### Status

`BNB` remains paused for Trend Bonus V1.

### Reason

Current offline evidence has not yet shown a sufficiently stable path that clearly improves the `MASTR` baseline without introducing unacceptable quality loss.

### Action

Do not include `BNB` in the current Trend Bonus V1 candidate profile set.

---

## Recommended Routing Rule

The current candidate routing rule is:

### In `RANGE`

- reversal engine remains the primary signal family

### In `TREND_STRONG_LONG` / `TREND_STRONG_SHORT`

- trend engine becomes the primary signal family
- reverse-direction reversal execution should remain hard-blocked

### Coin-Specific Trend Entry

- `BTC`: `pullback`
- `XRP`: `pullback`
- `DOGE`: `retest`
- `BNB`: disabled / paused

---

## Reproducibility Commands

## Offline Promotion Gate

This gate is offline-only and applies to the `4y_full` snapshot scope (not tail slices).

- basis: `ΔM→B` vs `MASTR`
- min `ΔM→B ann`: `>= 0.0%`
- max `ΔM→B dd`: `<= +0.5%`
- min `trend_exec`: `>= 20`

Tail slices (`--tail-bars`) are treated as sanity checks only due to low trade counts.
Their summaries are recorded in the draft JSON under `metrics_snapshot.tail_windows`.

### Gate Evaluation (4y_full)

```powershell
$env:PYTHONDONTWRITEBYTECODE=1
python eval_trend_bonus_v1_promotion_gate.py --draft config/drafts/trend_bonus_v1_coin_profiles.json
```

Expected evaluation result (from current draft JSON):

| Coin | status | enabled | ΔM→B ann | ΔM→B dd | trend_exec | PASS |
| --- | --- | --- | ---: | ---: | ---: | --- |
| `BTC` | candidate | 1 | 7.1% | +0.0% | 60 | PASS |
| `XRP` | candidate | 1 | 2.0% | +0.0% | 29 | PASS |
| `DOGE` | candidate | 1 | 4.4% | +0.0% | 44 | PASS |
| `BNB` | paused | 0 |  |  | 0 | FAIL |

### BTC / XRP Draft Candidate

```powershell
$env:PYTHONDONTWRITEBYTECODE=1
python run_trend_bonus_v1_backtest.py --coin BTC XRP --profile btc_xrp
```

### DOGE Draft Candidate

```powershell
$env:PYTHONDONTWRITEBYTECODE=1
python run_trend_bonus_v1_backtest.py --coin DOGE --profile doge
```

### One-Click via Draft JSON

```powershell
$env:PYTHONDONTWRITEBYTECODE=1
python run_trend_bonus_v1_backtest.py --draft-profile-file config/drafts/trend_bonus_v1_coin_profiles.json --coin BTC XRP DOGE BNB
```

Fast check (tail slice):

```powershell
$env:PYTHONDONTWRITEBYTECODE=1
python run_trend_bonus_v1_backtest.py --draft-profile-file config/drafts/trend_bonus_v1_coin_profiles.json --coin BTC XRP DOGE BNB --tail-bars 50000
```

---

## Configuration-Oriented Draft Mapping

The following section rewrites the same draft decision in a configuration-oriented form.

It is still documentation only.
It is not a live config file.

### Suggested Field Semantics

- `trend_bonus_enabled`: whether the coin currently participates in offline Trend Bonus V1 candidate flow
- `entry_mode`: selected trend entry family for the coin
- `strict_rev_block`: whether reverse-direction reversal execution is hard-blocked in strong trend regime
- `rev_fail_mode`: offline-only reversal hypothesis failure mode
- `status`: current recommendation state for the coin

### Draft Coin Profile Blocks

```yaml
trend_bonus_v1_coin_profiles:
  BTC:
    status: candidate
    trend_bonus_enabled: true
    regime_route:
      range: reversal_primary
      trend_strong: trend_primary
    entry_mode: pullback
    strict_rev_block: true
    rev_fail_mode: safe
    params:
      break_bps: 0.0
      confirm_bps: 0.0003
      retest_bps: 0.0002
      reclaim_bps: 0.0004
      vol_trend_min: 0.8
      vol_trend_max: 8.0
      min_gap_bars: 80
      trend_di: 1
      bar_pos_min: 0.55
      trend_max_hold: 2160
      rev_fail_bars: 3
      rev_fail_atr: 0.2
      rev_fail_on_flip: 1
      rev_fail_needs_trend: 1

  XRP:
    status: candidate
    trend_bonus_enabled: true
    regime_route:
      range: reversal_primary
      trend_strong: trend_primary
    entry_mode: pullback
    strict_rev_block: true
    rev_fail_mode: safe
    params:
      break_bps: 0.0
      confirm_bps: 0.0003
      retest_bps: 0.0002
      reclaim_bps: 0.0004
      vol_trend_min: 0.8
      vol_trend_max: 8.0
      min_gap_bars: 80
      trend_di: 1
      bar_pos_min: 0.55
      trend_max_hold: 2160
      rev_fail_bars: 3
      rev_fail_atr: 0.2
      rev_fail_on_flip: 1
      rev_fail_needs_trend: 1

  DOGE:
    status: candidate
    trend_bonus_enabled: true
    regime_route:
      range: reversal_primary
      trend_strong: trend_primary
    entry_mode: retest
    strict_rev_block: true
    rev_fail_mode: safe
    params:
      break_bps: 0.0005
      adx_enter: 35.0
      bias_enter: 0.04
      touch_k: 6
      retest_window: 24
      retest_bps: 0.0015
      reclaim_bps: 0.0003
      vol_trend_min: 1.0
      vol_trend_max: 8.0
      min_gap_bars: 160
      trend_di: 1
      bar_pos_min: 0.55
      trend_max_hold: 2160
      rev_fail_bars: 0
      rev_fail_atr: 0.0
      rev_fail_on_flip: 0
      rev_fail_needs_trend: 1

  BNB:
    status: paused
    trend_bonus_enabled: false
    regime_route:
      range: reversal_primary
      trend_strong: disabled
    entry_mode: none
    strict_rev_block: true
    rev_fail_mode: safe
    params: {}
```

### Practical Mapping Intention

If this draft is later translated into implementation artifacts, the expected mapping is:

- one per-coin feature flag or profile selector
- one per-coin trend entry mode
- one per-coin trend parameter block
- one global rule that reversal remains primary outside `TREND_STRONG`
- one global rule that reverse-direction reversal execution is blocked inside `TREND_STRONG`

### Non-Translation Rules

The YAML block above must not be treated as an instruction to:

- overwrite current production strategy JSON
- activate live Trend Bonus V1 directly
- merge `BTC/XRP/DOGE` into a shared final strategy template

It is only a bridge format to make later config drafting easier.

---

## Current Recommendation

### Ready for Next Offline Stage

- `BTC`
- `XRP`
- `DOGE`

### Not Ready for Next Offline Stage

- `BNB`

### Next Action

Use this draft profile table as the source document for any later:

- gray-release design discussion
- per-coin feature-flag plan
- per-coin configuration draft
- additional DOGE / XRP neighborhood validation if needed

---

## Final Rule for This Draft

This file is a profile draft only.

Until later validation is explicitly completed:

- production remains frozen
- no live-path files should be changed
- no current production strategy JSON should be overwritten by these parameters
