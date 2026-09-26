# Orthogonal state P1/P2 landed

Status: implemented 2026-08-22  
Frozen spec: [ORTHOGONAL_STATE_BASELINE_20260822.md](ORTHOGONAL_STATE_BASELINE_20260822.md).

## Enforced vs shadow

- V5_ORTHOGONAL_SHADOW=1: jsonl compare vs old RegimeRouter (fail-open).
- V5_ORTHOGONAL_P1=1: real 24-coin breadth, BTCShock lifecycle, FAST_PROBE, fast reverse EXIT.
- V5_ORTHOGONAL_P2=1: rolling BTC corr/beta size overlay + staged probe to 15m to 1h to full.
- V5_ORTHOGONAL_ENFORCE=1: new opens consume OrthogonalPermission (engine/direction/entry_mode/allow_add).

Old RegimeRouter still classifies and writes shadow. ENFORCE=0 keeps the old live path. ENFORCE=1 makes orthogonal the open gate.

**2026-08-23：** 组合级 `PortfolioRegimeClassifier`（全局唯一 TREND/MR/NONE + NONE 过桥）冻结见 [PORTFOLIO_REGIME_BASELINE_20260823.md](PORTFOLIO_REGIME_BASELINE_20260823.md)。P1/P2 四层状态保留；引擎选择将提升至组合级，RegimeRouter 逐币选引擎职责待修订落地。

## ENFORCE rules

- UNKNOWN / BLOCKED / SHOCK: no new MR or TREND opens.
- Existing positions: apply position_directive only. UNKNOWN does not flatten.
- SHOCK: PROTECT plus cancel-intent for unfilled opens; no flatten/reverse from shock itself.
- FAST_PROBE tagged engine_source=TREND and entry_mode=FAST_PROBE. Rejected probes EXIT; no MR handoff.
- ENFORCE exception on a new open is fail-closed. The live loop is not crashed.
- Daily loss / KillSwitch remain higher priority.

## Still gated / remaining risk

- 30-day replay calibration (baseline section 10.14) is not done.
- Thresholds are env knobs, not historically fitted.
- 24-coin votes accumulate as each coin agent ticks; FAST 3m windows increment on the BTC 3m clock. If BTC is not in the live universe, shock/FAST will stall.
- Mid-corr tighter omega is a size overlay, not a change to MR omega / 4H edge / ladder formulas.
- This landing does not restart the current live process; flags apply on next start.
