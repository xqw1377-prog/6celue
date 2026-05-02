# Trend Bonus V1 Candidate Summary

## Purpose

This document summarizes the current offline candidate status for Trend Bonus V1 after localized validation on:

- `BTC`
- `XRP`
- `DOGE`
- `BNB`
- control symbols `ETH` and `LINK`

It is a human-readable decision summary.
It does not replace the parameter draft or the JSON draft artifact.

---

## Safety Boundary

This summary is still governed by the existing offline-only rule set:

- production V5 Live Stable remains frozen
- no live-path integration is authorized
- no production strategy JSON should be overwritten by the candidate parameters
- all conclusions here are for offline candidate selection and later gray-design discussion only

---

## Executive Decision

### Current Main Candidates

- `BTC`
- `XRP`
- `DOGE`

### Current Pause

- `BNB`

### Control / Observation Only

- `ETH`
- `LINK`

### Current Expansion Decision

Do not expand the main pilot universe beyond `BTC / XRP / DOGE` at this stage.

Reason:

- `BTC`, `XRP`, and `DOGE` now have reproducible positive paths versus `MASTR`
- `BNB` does not yet have an accepted positive path
- `ETH` is only weakly positive and should remain an observation case
- `LINK` has attractive trend-only behavior but does not improve full-system quality enough to join the current candidate set

---

## Candidate Table

| Coin | Status | Entry Mode | Relative Conclusion vs `MASTR` | Recommendation |
| --- | --- | --- | --- | --- |
| `BTC` | candidate | `pullback` | clear positive uplift | keep advancing |
| `XRP` | candidate | `pullback` | moderate positive uplift | keep advancing |
| `DOGE` | candidate | `retest` | positive uplift after much longer trend hold | keep advancing |
| `BNB` | paused | none | no accepted stable positive path | pause |
| `ETH` | observe | `pullback` test only | weak positive uplift | observe only |
| `LINK` | control-negative | `pullback` test only | full-system quality not improved enough | do not promote |

---

## Why This Work Was Meaningful

The current offline cycle produced three important outcomes.

### 1. Trend Bonus V1 is not universally good or bad

The result is not:

- all coins should use trend bonus
- no coins should use trend bonus

The actual conclusion is coin-specific:

- some coins clearly benefit
- some coins should pause
- some coins remain observation-only

This validates the rule that final configs must be independently optimized per coin.

### 2. Entry style is coin-dependent

The winning structure is not shared across all symbols:

- `BTC` and `XRP` prefer `pullback`
- `DOGE` prefers `retest`
- `LINK` does not justify direct promotion with the same `pullback` profile even though trend-only trades look attractive

### 3. DOGE exposed a structural lesson

The most important DOGE lesson is not a small basis-point tweak.

It is this:

- if `trend-max-hold` is too short, trend trades are cut by the shared exit engine before the one-sided move is captured

That finding is useful beyond DOGE because it clarifies what failure mode to watch when evaluating future high-beta symbols.

---

## Coin-by-Coin Summary

## BTC

### Decision

Keep as a main candidate.

### Current Accepted Direction

- `entry_mode=pullback`
- long trend hold
- hard reversal blocking in strong trend
- safe reversal-fail handling retained

### Dual Profile (stable vs aggressive)

Two BTC variants are maintained to support later gray-release toggling:

- `stable` (default offline reference)
- `aggressive` (higher trend participation density while keeping the gate pass)

Repro:

- stable: `python run_trend_bonus_v1_backtest.py --draft-profile-file config/drafts/trend_bonus_v1_coin_profiles_btc_stable.json --coin BTC`
- aggressive: `python run_trend_bonus_v1_backtest.py --draft-profile-file config/drafts/trend_bonus_v1_coin_profiles_btc_aggressive.json --coin BTC`

### Current Snapshot (4y full)

Relative to `MASTR`:

- stable: `ΔM→B ann=+7.1% dd=+0.0% r/dd=+1.00 wr=+0.3% trend_exec=60`
- aggressive: `ΔM→B ann=+9.7% dd=+0.0% r/dd=+1.30 wr=+0.7% trend_exec=61`

Interpretation:

`BTC` is the clearest large-cap validation that the `pullback` route adds value without requiring fresh breakout chasing.
The aggressive variant slightly increases trend execution while preserving the offline promotion gate pass.

---

## XRP

### Decision

Keep as a main candidate.

### Current Accepted Direction

- `entry_mode=pullback`
- long trend hold is essential
- hard reversal blocking in strong trend
- safe reversal-fail handling retained

### Dual Profile (stable vs aggressive)

Two XRP variants are maintained to support later gray-release toggling:

- `stable` (default offline reference)
- `aggressive` (higher trend execution while keeping the gate pass)

Repro:

- stable: `python run_trend_bonus_v1_backtest.py --draft-profile-file config/drafts/trend_bonus_v1_coin_profiles_xrp_stable.json --coin XRP`
- aggressive: `python run_trend_bonus_v1_backtest.py --draft-profile-file config/drafts/trend_bonus_v1_coin_profiles_xrp_aggressive.json --coin XRP`

### Current Snapshot

Relative to `MASTR`:

- stable: `ΔM→B ann=+2.0% dd=+0.0% r/dd=+0.20 wr=-0.3% trend_exec=29`
- aggressive: `ΔM→B ann=+0.1% dd=+0.0% r/dd=+0.00 wr=-1.1% trend_exec=78`

Interpretation:

`XRP` is positive but not as strong as `BTC`. It remains acceptable and worth keeping in the candidate set.

---

## DOGE

### Decision

Keep as a main candidate.

### Current Accepted Direction

- `entry_mode=retest`
- stronger DOGE-specific regime filter
- much longer `trend-max-hold=2160`
- hard reversal blocking in strong trend

### Dual Profile (stable vs aggressive)

Two DOGE variants are maintained to support later gray-release toggling:

- `stable` (default offline reference)
- `aggressive` (higher trend execution while keeping the gate pass)

Repro:

- stable: `python run_trend_bonus_v1_backtest.py --draft-profile-file config/drafts/trend_bonus_v1_coin_profiles_doge_stable.json --coin DOGE`
- aggressive: `python run_trend_bonus_v1_backtest.py --draft-profile-file config/drafts/trend_bonus_v1_coin_profiles_doge_aggressive.json --coin DOGE`

### Current Snapshot

Relative to `MASTR`:

- stable: `ΔM→B ann=+4.4% dd=+0.0% r/dd=+0.80 wr=-0.2% trend_exec=44`
- aggressive: `ΔM→B ann=+10.2% dd=+0.0% r/dd=+1.80 wr=+0.3% trend_exec=104`

Trend-only slice:

- stable: `ann=8.1% dd=3.8% r/dd=2.10 wr=70.5% trades=44`
- aggressive: `ann=16.2% dd=5.6% r/dd=2.90 wr=78.8% trades=104`

Interpretation:

`DOGE` became a valid candidate only after extending trend hold materially. This is the clearest proof that exit horizon, not only entry tuning, can determine whether trend bonus adds value.

---

## BNB

### Decision

Pause.

### Current Interpretation

`BNB` has not yet produced a sufficiently stable positive path that justifies promotion into the current candidate set.

### Action

Keep `BNB` outside the active Trend Bonus V1 candidate universe for now.

---

## ETH

### Decision

Observation only.

### Test Route

`ETH` was tested using the current `BTC/XRP`-style `pullback` candidate route.

### Current Snapshot

Relative to `MASTR`:

- `ΔM→B ann=+1.7%`
- `dd=+0.0%`
- `r/dd=+0.20`
- `wr=+0.1%`

Interpretation:

`ETH` is weakly positive. This is enough to justify further observation, but not enough to promote it into the current main candidate set.

---

## LINK

### Decision

Keep as a negative control / non-promotion case.

### Test Route

`LINK` was tested using the current `BTC/XRP`-style `pullback` candidate route.

### Current Snapshot

Relative to `MASTR`:

- `ΔM→B ann=+3.5%`
- `dd=+1.6%`
- `r/dd=-6.00`
- `wr=-0.2%`

Trend-only slice:

- `ann=32.5%`
- `dd=1.2%`
- `r/dd=26.60`
- `wr=74.6%`
- `trades=165`

Interpretation:

`LINK` is important because it shows a useful warning pattern:

- trend-only trades can look very good
- yet the full merged system can still fail to improve enough

This makes `LINK` a valuable control symbol, but not a candidate for current promotion.

---

## Current Recommended Universe

### Promote as Offline Candidates

- `BTC`
- `XRP`
- `DOGE`

### Keep Paused

- `BNB`

### Keep as Observation / Control

- `ETH`
- `LINK`

---

## Reproducibility Commands

### Main Candidate Review

```powershell
$env:PYTHONDONTWRITEBYTECODE=1
python run_trend_bonus_v1_backtest.py --draft-profile-file config/drafts/trend_bonus_v1_coin_profiles.json --coin BTC XRP DOGE BNB
```

### DOGE Direct Profile Check

```powershell
$env:PYTHONDONTWRITEBYTECODE=1
python run_trend_bonus_v1_backtest.py --coin DOGE --profile doge
```

### ETH / LINK Control Check

```powershell
$env:PYTHONDONTWRITEBYTECODE=1
python run_trend_bonus_v1_backtest.py --coin ETH LINK --entry-mode pullback --confirm-bps 0.0003 --retest-bps 0.0002 --reclaim-bps 0.0004 --vol-trend-min 0.8 --vol-trend-max 8.0 --min-gap-bars 80 --trend-di 1 --bar-pos-min 0.55 --trend-max-hold 2160 --break-bps 0.0 --strict-rev-block 1 --rev-fail-bars 3 --rev-fail-atr 0.2 --rev-fail-on-flip 1 --rev-fail-needs-trend 1 --rev-fail-mode safe
```

---

## Final Decision at This Stage

Trend Bonus V1 has produced meaningful offline results.

The current decision is:

- keep advancing with `BTC / XRP / DOGE`
- keep `BNB` paused
- keep `ETH` as observation only
- keep `LINK` as a negative control / non-promotion reference

Do not expand the active candidate universe further until there is a clear reason to do so.
