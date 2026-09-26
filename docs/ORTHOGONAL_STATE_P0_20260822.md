# Orthogonal state P0 landed (shadow only)

Status: implemented 2026-08-22  
Live trading: **unchanged** — still `RegimeRouter` / `RegimeDecision` / agent+trader path.

Frozen spec: [ORTHOGONAL_STATE_BASELINE_20260822.md](ORTHOGONAL_STATE_BASELINE_20260822.md). Do not silently drift.

## What landed

New package `engine/orthogonal/`:

- `CoinTrend` — UP/DOWN/NONE/UNKNOWN, completed 4H only, structure AND EMA50/200+slope, standardized distance, enter-strict / stay-wide, 1-bar soft fade, hard fail immediate, no UP↔DOWN, UNKNOWN on missing data.
- `MarketBreadth` — conservative P0 stub (never fakes RISK_ON). BTC excluded from votes. P1 confirm machine present, gated by `V5_ORTHOGONAL_P1=0`.
- `BTCShock` — 3m ±2% or 4–6× vol + volume spike; lifecycle NORMAL→SHOCK→OBSERVING→FAST_TRANSITION→CONFIRMED/REJECTED. SHOCK ⇒ PROTECT only.
- `PositionDirective` — HOLD/PROTECT/REDUCE/EXIT, tighten-only, classify change is not an exit.
- `OrthogonalPermission` — new combinator type. **Not** `RegimeDecision`. Not consumed for live orders.

## Shadow

After the existing classify in `engine/live/agent.py`, `maybe_record_orthogonal_shadow` writes (fail-open):

- `state_live/orthogonal_shadow.jsonl` (on change)
- `state_live/orthogonal_shadow_last.json`
- persist windows in `state_live/orthogonal_state.json` (CoinTrend last 4H, shock phase, confirmation_phase)

## Gates

| Env | Default | Live |
|---|---|---|
| `V5_ORTHOGONAL_SHADOW` | 1 | on (record/compare) |
| `V5_ORTHOGONAL_ENFORCE` | 0 | **must stay 0** — `start_live14.ps1` does not set 1 |
| `V5_ORTHOGONAL_P1` | 0 | FAST_PROBE / RISK_ON full path off |

Daily loss / KillSwitch remain highest priority and are outside this design. MR kernel formulas are untouched.

## Superseded for live flags

P1/P2 + ENFORCE landed: see [ORTHOGONAL_STATE_P1P2_20260822.md](ORTHOGONAL_STATE_P1P2_20260822.md). P0 machines remain the CoinTrend / directive core.
