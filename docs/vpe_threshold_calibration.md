# VPE Threshold Calibration (Offline)

This note records offline-only findings for VPE thresholds and the VACUUM branch.

## Repro Commands (Windows PowerShell)

Dynamic trend thresholds + VACUUM on:

```powershell
$env:VPE_DECISION_ENABLE="1"
$env:VPE_DYNAMIC_THRESH_ENABLE="1"
$env:VPE_DYNAMIC_TREND_PCTL="90"
$env:VPE_VACUUM_ENABLE="1"
python run_v5.py --skip-sync --coin LINK
python run_v5.py --skip-sync --coin BNB
```

Dynamic trend thresholds + VACUUM off:

```powershell
$env:VPE_DECISION_ENABLE="1"
$env:VPE_DYNAMIC_THRESH_ENABLE="1"
$env:VPE_DYNAMIC_TREND_PCTL="90"
$env:VPE_VACUUM_ENABLE="0"
python run_v5.py --skip-sync --coin LINK
python run_v5.py --skip-sync --coin BNB
```

30d touch-sample probe (1m -> 3m, touching 4H rails):

```powershell
python scripts/vpe_distribution_probe.py --days 30 --symbols BTCUSDT LINKUSDT BNBUSDT --out-md data/vpe_probe/vpe_probe_30d_btc_link_bnb.md
```

## Findings

### Post Filter Split (BTC, 4y)

The key control knob is the post filter after VPE:

`4H edge touch -> vpe_filter_signals -> filter_signals_post_vpe -> bt_v4`

BTC results with dynamic trend thresholds (`VPE_DYNAMIC_THRESH_ENABLE=1`, `VPE_DYNAMIC_TREND_PCTL=90`):

- Post filter = `is_event + kappa` only (no `vol_ratio`): signal=485,093, ann=118.8%, dd=10.9%, pf=4.65
- Post filter = `is_event + kappa + vol_ratio` (no `omega`, no `adx`): signal=74,055, ann=145.8%, dd=10.8%, pf=4.77
- Reference (strategy JSON baseline, includes `omega + vol_ratio` hard veto): signal=31,222, ann=144.6%, dd=7.4%, pf=5.18

Conclusion (offline): removing `omega` as a hard veto materially worsens BTC stability; keeping `vol_ratio` is necessary but not sufficient.

### Soft Omega Veto (Post Filter)

`filter_signals_post_vpe` now supports a controlled omega veto via env vars (offline experiments):

- `VPE_POST_OMEGA_MODE=off|low_only|range`
- `VPE_POST_OMEGA_LOW_MULT` (default `1.0`)
- `VPE_POST_OMEGA_HIGH_MULT` (default `1.0`)

BTC (4y, dynamic p90, `VPE_VACUUM_ENABLE=1`):

- `VPE_POST_OMEGA_MODE=off` (no omega): signal=74,055, ann=145.8%, dd=10.8%, pf=4.77
- `VPE_POST_OMEGA_MODE=low_only` (keep omega_low only): signal=51,778, ann=133.2%, dd=8.9%, pf=4.71
- `VPE_POST_OMEGA_MODE=range` (omega range as in config): signal=31,222, ann=144.6%, dd=7.4%, pf=5.18
- `VPE_POST_OMEGA_MODE=range + VPE_POST_OMEGA_HIGH_MULT=1.33` (loosen high bound): signal=40,416, ann=136.6%, dd=8.1%, pf=5.15

BNB (4y, dynamic p90, `VPE_VACUUM_ENABLE=1`):

- BNB is sensitive to ADX post filtering (strategy config enables `adx_filter=true`).
- With `VPE_POST_OMEGA_MODE=range` (and ADX enabled via config): signal=55,567, ann=275.1%, dd=8.8%, pf=5.21.

### 30d Touch Distribution (Rail Touches)

See: `data/vpe_probe/vpe_probe_30d_btc_link_bnb.md`

VACUUM is intended to represent “low turnover + high displacement/efficiency”. On touch samples, v_ratio p25 is around:
- BTC ~0.326
- LINK ~0.361
- BNB ~0.378

Current `VPE_V_VAC_MAX=0.7` is above the median touch v_ratio for these symbols, so it is not selective.

## Suggested Next Move (Offline)

- Default `VPE_VACUUM_ENABLE=0` in offline validation until a stricter VACUUM threshold set is proven beneficial.
- If we want to keep VACUUM, re-test with a more selective v_ratio cap (e.g. `VPE_V_VAC_MAX≈0.35`) and higher k/e mins aligned with p90 touch samples (`k≈2.1`, `e≈2.2`), then rerun LINK/BNB 4y.

## BTC 6-Case Weak-Omega Experiment Matrix (Offline)

Goal:

- Keep more signal flow than the baseline `31,222`
- Pull drawdown back toward the BTC baseline (`dd≈7.4%`)
- Preserve `pf>=5` if possible
- Confirm whether higher trend selectivity and tighter VACUUM gating can offset the weak-omega expansion

Fixed assumptions for all 6 runs:

- `VPE_DECISION_ENABLE=1`
- `VPE_DYNAMIC_THRESH_ENABLE=1`
- `VPE_POST_OMEGA_MODE=range`
- `VPE_POST_OMEGA_LOW_MULT=1.0`
- coin = `BTC`
- offline only (`run_v5.py --skip-sync --coin BTC`)

### Cases

| Case | `VPE_POST_OMEGA_HIGH_MULT` | `VPE_DYNAMIC_TREND_PCTL` | `VPE_VACUUM_ENABLE` | Primary purpose |
| --- | --- | --- | --- | --- |
| BTC-A1 | `1.20` | `90` | `1` | Mild weak-omega, current dynamic baseline |
| BTC-A2 | `1.20` | `92` | `1` | Test whether slightly stricter trend blocking cuts DD |
| BTC-A3 | `1.20` | `95` | `1` | Stronger trend selectivity under mild weak-omega |
| BTC-B1 | `1.33` | `90` | `1` | Larger weak-omega expansion, measure signal/DD tradeoff |
| BTC-B2 | `1.33` | `92` | `1` | Check if stronger trend gating rescues the 1.33 regime |
| BTC-B3 | `1.33` | `92` | `0` | Isolate whether VACUUM is hurting or helping under weak-omega |

### What to watch

- `signal` / `交易/年`: should stay above baseline if weak-omega is still contributing
- `DD%`: target is to move down from `8.x` toward `7.4`
- `PF`: prefer `>=5.0`
- `trend_block`: should rise when `VPE_DYNAMIC_TREND_PCTL` is pushed higher
- `vacuum`: compare `BTC-B2` vs `BTC-B3` to decide if VACUUM should stay enabled for BTC
- `fallback`: if fallback dominates too heavily even after tuning, VPE is still not selective enough

### PowerShell command template

```powershell
Get-ChildItem Env:VPE_* -ErrorAction SilentlyContinue | Remove-Item -ErrorAction SilentlyContinue
$env:PYTHONDONTWRITEBYTECODE="1"
$env:VPE_DECISION_ENABLE="1"
$env:VPE_DYNAMIC_THRESH_ENABLE="1"
$env:VPE_DYNAMIC_TREND_PCTL="<PCTL>"
$env:VPE_VACUUM_ENABLE="<VACUUM>"
$env:VPE_POST_OMEGA_MODE="range"
$env:VPE_POST_OMEGA_LOW_MULT="<LOW_MULT>"
$env:VPE_POST_OMEGA_HIGH_MULT="<HIGH_MULT>"
python run_v5.py --skip-sync --coin BTC
```

### Result capture template

Notes:

- `rearm` is the count of reversals kept during the post-trend recheck window (aka `recheck_keep`).
- The runner may also print `VPE二次审查: arm=... keep=... block=...` when recheck is active.

| Case | signal | trades/yr | ann% | DD% | WR% | PF | MaxCL | wall | trend_block | rearm | recheck_arm | recheck_block | vacuum | fallback | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| BTC-A1 | 37,209 | 231.1 | 138.4% | 8.8% | 75.3% | 5.12 | 3 | 42,910 | 23,723 | 623 |  |  | 9,841 | 446,357 | high_mult=1.20, pctl=90, vacuum=1 |
| BTC-A2 | 37,209 | 231.1 | 138.4% | 8.8% | 75.3% | 5.12 | 3 | 42,910 | 22,251 | 621 |  |  | 10,672 | 447,000 | high_mult=1.20, pctl=92, vacuum=1 |
| BTC-A3 | 37,209 | 231.1 | 138.4% | 8.8% | 75.3% | 5.12 | 3 | 42,910 | 20,823 | 620 |  |  | 11,398 | 447,703 | high_mult=1.20, pctl=95, vacuum=1 |
| BTC-B1 | 40,416 | 227.9 | 136.6% | 8.1% | 74.4% | 5.15 | 3 | 42,910 | 23,723 | 623 |  |  | 9,841 | 446,357 | high_mult=1.33, pctl=90, vacuum=1 |
| BTC-B2 | 40,416 | 227.9 | 136.6% | 8.1% | 74.4% | 5.15 | 3 | 42,910 | 22,251 | 621 |  |  | 10,672 | 447,000 | high_mult=1.33, pctl=92, vacuum=1 |
| BTC-B3 | 40,416 | 227.9 | 136.6% | 8.1% | 74.4% | 5.15 | 3 | 42,910 | 22,251 | 621 |  |  | 0 | 457,672 | high_mult=1.33, pctl=92, vacuum=0 |
| BTC-C1 | 46,299 | 229.1 | 136.8% | 7.4% | 74.5% | 5.26 | 4 | 117,067 | 23,406 | 607 |  |  | 0 | 382,374 | low_mult=0.70, high_mult=1.33, pctl=90, vacuum=0 |
| BTC-C2 (best) | 47,561 |  | 139.1% | 7.4% | 74.6% | 5.33 |  |  |  |  |  |  |  |  | low_mult=0.66, high_mult=1.35 |

### Key findings

1. **Omega band width dominates**: `high_mult` changes signal flow (1.20 vs 1.33), and `low_mult` can unlock a strict-but-safe expansion.
2. **trend_pctl has no effect (within A/B set)**: Changing from 90 → 92 → 95 produces identical results across all metrics.
3. **VACUUM has no effect on BTC**: Disabling VACUUM (B3) yields the exact same results as enabling it (B2). The vacuum gate is not selective for BTC.
4. **Sweet spot found**: shrinking the omega low bound while loosening the high bound recovers baseline DD with higher signal flow and PF.
5. **Current best**: `low_mult=0.66, high_mult=1.35` achieves signal=47,561 (+52% vs 31,222), DD=7.4% (= baseline), PF=5.33 (> 5.18), WR=74.6%, ann=139.1%.

### Current best BTC config (offline)

```powershell
Get-ChildItem Env:VPE_* -ErrorAction SilentlyContinue | Remove-Item -ErrorAction SilentlyContinue
$env:PYTHONDONTWRITEBYTECODE="1"
$env:VPE_DECISION_ENABLE="1"
$env:VPE_DYNAMIC_THRESH_ENABLE="1"
$env:VPE_DYNAMIC_TREND_PCTL="90"
$env:VPE_VACUUM_ENABLE="0"
$env:VPE_POST_OMEGA_MODE="range"
$env:VPE_POST_OMEGA_LOW_MULT="0.66"
$env:VPE_POST_OMEGA_HIGH_MULT="1.35"
python run_v5.py --skip-sync --coin BTC
```

### Decision rule after the 6 runs

- If `1.20` cases recover DD without collapsing signal flow, BTC should stay in the mild weak-omega regime.
- If `1.33` cases keep PF near baseline while preserving materially more signals than `31,222`, keep `1.33` as the candidate search zone.
- If `BTC-B3` beats `BTC-B2`, disable VACUUM for BTC during the next calibration round.
- If none of the 6 cases reach `PF>=5` with `DD<=8`, the next move should be tightening static/dynamic trend thresholds rather than weakening omega further.
