"""Orthogonal permission combinator.

Consumed for live orders only when V5_ORTHOGONAL_ENFORCE=1.
Does not replace RegimeDecision; that path still runs for shadow compare.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from engine.orthogonal.btc_shock import BTCShockState
from engine.orthogonal.coin_trend import CoinTrendState
from engine.orthogonal.market_breadth import MarketBreadthState
from engine.orthogonal.position_directive import PositionDirectiveBook
from engine.orthogonal.constants import (
    BREADTH_MIXED,
    BREADTH_RISK_OFF,
    BREADTH_RISK_ON,
    BREADTH_UNKNOWN,
    COIN_DOWN,
    COIN_NONE,
    COIN_UNKNOWN,
    COIN_UP,
    CORR_HIGH,
    CORR_LOW,
    CORR_MID,
    DIR_HOLD,
    DIR_PROTECT,
    DIR_REDUCE,
    DIR_EXIT,
    ENGINE_MR,
    ENGINE_NONE,
    ENGINE_TREND,
    ENTRY_BLOCKED,
    ENTRY_FAST_PROBE,
    ENTRY_NORMAL,
    PHASE_CONFIRMED,
    PHASE_FAST_TRANSITION,
    PHASE_OBSERVING,
    PHASE_REJECTED,
    PHASE_SHOCK,
    RULE_VERSION,
    SHOCK_DOWN,
    SHOCK_UP,
    SIDE_LONG,
    SIDE_NONE,
    SIDE_SHORT,
    SRC_FAST,
    STAGE_FULL,
    STAGE_H1,
    STAGE_M15,
    STAGE_PROBE,
    BTC_Q_READY,
    GATE_BLOCK,
    GATE_PASS,
    GATE_PROBE_ONLY,
    GATE_UNKNOWN,
    REASON_BTC_DATA_UNKNOWN,
    REASON_BREADTH_DETERIORATING,
    SHOCK_UNKNOWN,
    env_float,
    p1_enabled,
    p2_enabled,
)


@dataclass(frozen=True)
class OrthogonalPermission:
    allowed_engine: str
    allowed_direction: str
    entry_mode: str
    max_position_multiplier: float
    allow_add: bool
    position_directive: str
    reason_codes: tuple[str, ...]
    state_snapshot_version: str
    current_entry_gate: str = GATE_PASS

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["reason_codes"] = list(self.reason_codes)
        return d


def _stage_mult(stage: str, probe_mult: float) -> float:
    if stage == STAGE_FULL:
        return 1.0
    if stage == STAGE_H1:
        return env_float("V5_ORTHO_STAGE1H_MULT", 0.60)
    if stage == STAGE_M15:
        return env_float("V5_ORTHO_STAGE15_MULT", 0.35)
    return probe_mult


def _fast_confirmed(breadth: MarketBreadthState) -> bool:
    return (
        breadth.confirmation_source == SRC_FAST
        and breadth.confirmation_phase == PHASE_CONFIRMED
    )


def _fast_path_rejected(breadth: MarketBreadthState, shock: BTCShockState) -> bool:
    """FAST confirmation itself failed. One-bar shock REJECTED after observe
    timeout / retrace / UNKNOWN recovery is not a probe failure.
    """
    if (
        breadth.confirmation_source == SRC_FAST
        and breadth.confirmation_phase == PHASE_REJECTED
    ):
        return True
    if shock.phase != PHASE_REJECTED:
        return False
    return str(getattr(shock, "reason", "") or "") == "fast_transition_rejected"


def combine_permission(
    *,
    symbol: str,
    coin: CoinTrendState,
    breadth: MarketBreadthState,
    shock: BTCShockState,
    book: PositionDirectiveBook | None = None,
    side: str = "",
    batch: str = "0",
    bar_ts_ms: int = 0,
    classify_changed: bool = False,
    structure_break: bool = False,
    fast_reverse_confirmed: bool = False,
    probe_open: bool = False,
    corr_bucket: str = "",
    corr: float = 0.0,
    stage: str = "",
    has_long: bool = False,
    has_short: bool = False,
    last_btc_ts: int | None = None,
    btc_quality: str | None = None,
    now_ms: int = 0,
    near_4h: str | None = None,
    near_8h: str | None = None,
    day_1d: str | None = None,
    combined_dir: str | None = None,
    deteriorating: bool = False,
    down_trend_consensus: bool = False,
    breadth_improving: bool = False,
) -> OrthogonalPermission:
    reasons: list[str] = []
    engine = ENGINE_NONE
    direction = SIDE_NONE
    entry = ENTRY_BLOCKED
    mult = 0.0
    allow_add = False
    directive = DIR_HOLD
    probe_mult = env_float("V5_ORTHO_PROBE_MULT", 0.12)
    gate = GATE_PASS

    if last_btc_ts is not None or btc_quality:
        from engine.orthogonal.btc_quality import evaluate_btc_quality
        q = str(btc_quality or "").upper()
        if last_btc_ts is not None:
            qst = evaluate_btc_quality(last_btc_ts=int(last_btc_ts or 0), now_ms=int(now_ms or 0))
            if not q:
                q = qst.quality
            if int(last_btc_ts or 0) <= 0:
                q = "UNKNOWN"
        if q != BTC_Q_READY:
            reasons.append(REASON_BTC_DATA_UNKNOWN)
            ver = (
                f"{RULE_VERSION}|{int(bar_ts_ms or 0)}|{str(symbol or '').upper()}|"
                f"{coin.state}|{breadth.state}|{SHOCK_UNKNOWN}|UNKNOWN"
            )
            return OrthogonalPermission(
                allowed_engine=ENGINE_NONE,
                allowed_direction=SIDE_NONE,
                entry_mode=ENTRY_BLOCKED,
                max_position_multiplier=0.0,
                allow_add=False,
                position_directive=DIR_PROTECT,
                reason_codes=tuple(reasons + [f"ver={RULE_VERSION}"]),
                state_snapshot_version=ver,
                current_entry_gate=GATE_UNKNOWN,
            )

    shock_active = shock.state in {SHOCK_UP, SHOCK_DOWN} and shock.phase in {
        PHASE_SHOCK, PHASE_OBSERVING, PHASE_FAST_TRANSITION, "SHOCK",
    }
    shock_confirmed = shock.phase == PHASE_CONFIRMED and shock.state in {SHOCK_UP, SHOCK_DOWN}
    fast_ok = p1_enabled() and _fast_confirmed(breadth)
    rejected = p1_enabled() and _fast_path_rejected(breadth, shock)

    if coin.state == COIN_UNKNOWN:
        reasons.append("coin_unknown_block_new")
        directive = DIR_PROTECT
    if breadth.state == BREADTH_UNKNOWN:
        reasons.append("breadth_unknown_block_new")
        directive = DIR_PROTECT if directive == DIR_HOLD else directive

    if shock_active and not shock_confirmed:
        reasons.append("shock_protect_only")
        if shock.cancel_intent_codes:
            reasons.extend(str(c) for c in shock.cancel_intent_codes)
        directive = DIR_PROTECT
        entry = ENTRY_BLOCKED
        engine = ENGINE_NONE
        direction = SIDE_NONE
        allow_add = False
        mult = 0.0
    elif coin.state == COIN_UNKNOWN or breadth.state == BREADTH_UNKNOWN:
        entry = ENTRY_BLOCKED
        engine = ENGINE_NONE
        direction = SIDE_NONE
        allow_add = False
        mult = 0.0
    else:
        want_long = coin.state == COIN_UP
        want_short = coin.state == COIN_DOWN
        if want_long and breadth.state == BREADTH_RISK_ON:
            engine, direction, entry = ENGINE_TREND, SIDE_LONG, ENTRY_NORMAL
            stg = stage or STAGE_FULL
            if p2_enabled() and stg in {STAGE_PROBE, STAGE_M15, STAGE_H1}:
                mult = _stage_mult(stg, probe_mult)
                allow_add = stg in {STAGE_M15, STAGE_H1, STAGE_FULL} and stg != STAGE_PROBE
                reasons.append(f"staged_size_{stg.lower()}")
            else:
                mult, allow_add = 1.0, True
            reasons.append("trend_long_risk_on")
        elif want_short and breadth.state == BREADTH_RISK_OFF:
            if not down_trend_consensus:
                engine, direction, entry = ENGINE_NONE, SIDE_NONE, ENTRY_BLOCKED
                mult, allow_add = 0.0, False
                directive = DIR_PROTECT
                reasons.append("risk_off_no_auto_trend_short")
            else:
                engine, direction, entry = ENGINE_TREND, SIDE_SHORT, ENTRY_NORMAL
                stg = stage or STAGE_FULL
                if p2_enabled() and stg in {STAGE_PROBE, STAGE_M15, STAGE_H1}:
                    mult = _stage_mult(stg, probe_mult)
                    allow_add = stg in {STAGE_M15, STAGE_H1, STAGE_FULL} and stg != STAGE_PROBE
                    reasons.append(f"staged_size_{stg.lower()}")
                else:
                    mult, allow_add = 1.0, True
                reasons.append("trend_short_risk_off")
        elif want_short and breadth.state == BREADTH_RISK_ON:
            if fast_ok:
                # FAST RISK_ON vs CoinTrend DOWN: exit shorts first, then tiny long probe.
                engine, direction, entry = ENGINE_TREND, SIDE_LONG, ENTRY_FAST_PROBE
                mult, allow_add = probe_mult, False
                directive = DIR_EXIT
                reasons.append("exit_shorts_then_fast_probe_long")
            else:
                engine, direction, entry = ENGINE_NONE, SIDE_NONE, ENTRY_BLOCKED
                mult, allow_add = 0.0, False
                directive = DIR_PROTECT
                reasons.append("trend_short_vs_risk_on_protect")
        elif want_long and breadth.state == BREADTH_RISK_OFF:
            if fast_ok:
                engine, direction, entry = ENGINE_TREND, SIDE_SHORT, ENTRY_FAST_PROBE
                mult, allow_add = probe_mult, False
                directive = DIR_EXIT
                reasons.append("exit_longs_then_fast_probe_short")
            else:
                engine, direction, entry = ENGINE_NONE, SIDE_NONE, ENTRY_BLOCKED
                mult, allow_add = 0.0, False
                directive = DIR_PROTECT
                reasons.append("risk_off_no_add_long")
        elif want_long and breadth.state == BREADTH_MIXED:
            engine, direction, entry = ENGINE_TREND, SIDE_LONG, ENTRY_NORMAL
            mult, allow_add = 0.5, False
            reasons.append("trend_long_mixed")
        elif want_short and breadth.state == BREADTH_MIXED:
            engine, direction, entry = ENGINE_TREND, SIDE_SHORT, ENTRY_NORMAL
            mult, allow_add = 0.5, False
            reasons.append("trend_short_mixed")
        elif coin.state == COIN_NONE and p1_enabled() and fast_ok and breadth.state == BREADTH_RISK_ON:
            engine, direction, entry = ENGINE_TREND, SIDE_LONG, ENTRY_FAST_PROBE
            mult, allow_add = probe_mult, False
            reasons.append("fast_probe_long")
        elif coin.state == COIN_NONE and p1_enabled() and fast_ok and breadth.state == BREADTH_RISK_OFF:
            engine, direction, entry = ENGINE_TREND, SIDE_SHORT, ENTRY_FAST_PROBE
            mult, allow_add = probe_mult, False
            reasons.append("fast_probe_short")
        elif coin.state == COIN_NONE and breadth.state == BREADTH_MIXED and not shock_active:
            engine, direction, entry = ENGINE_MR, SIDE_NONE, ENTRY_BLOCKED
            mult, allow_add = 1.0, True
            reasons.append("mr_range_mixed")
        else:
            reasons.append("no_permission")
            engine, direction, entry = ENGINE_NONE, SIDE_NONE, ENTRY_BLOCKED

    if not p1_enabled() and entry == ENTRY_FAST_PROBE:
        reasons.append("p1_gated_fast_probe")
        engine, direction, entry = ENGINE_NONE, SIDE_NONE, ENTRY_BLOCKED
        mult, allow_add = 0.0, False

    if entry == ENTRY_FAST_PROBE:
        reasons.append("fast_probe_not_normal_trend")
        if coin.state != COIN_UP and direction == SIDE_LONG:
            reasons.append("probe_until_cointrend_up")
        if coin.state != COIN_DOWN and direction == SIDE_SHORT:
            reasons.append("probe_until_cointrend_down")

    # FAST confirmed opposite of current position: second exit path.
    pos_side = str(side or "").upper()
    if not pos_side:
        if has_long and not has_short:
            pos_side = SIDE_LONG
        elif has_short and not has_long:
            pos_side = SIDE_SHORT
    opposite = False
    if (fast_ok or shock_confirmed or fast_reverse_confirmed) and p1_enabled():
        if pos_side == SIDE_LONG and (
            breadth.state == BREADTH_RISK_OFF or shock.state == SHOCK_DOWN
        ):
            opposite = True
        if pos_side == SIDE_SHORT and (
            breadth.state == BREADTH_RISK_ON or shock.state == SHOCK_UP
        ):
            opposite = True
    if opposite:
        directive = DIR_EXIT
        reasons.append("fast_reverse_exit")
        fast_reverse_confirmed = True

    if structure_break:
        directive = DIR_REDUCE
        reasons.append("structure_break_reduce")
    if fast_reverse_confirmed and p1_enabled():
        if directive != DIR_EXIT:
            directive = DIR_EXIT
            reasons.append("fast_reverse_exit")
        if probe_open or rejected:
            reasons.append("fast_probe_fail_no_mr_handoff")
            if engine == ENGINE_MR:
                engine = ENGINE_NONE
                allow_add = False
    if rejected and probe_open:
        directive = DIR_EXIT
        reasons.append("fast_probe_rejected_exit")
        reasons.append("fast_probe_fail_no_mr_handoff")
        if engine == ENGINE_MR:
            engine = ENGINE_NONE

    if classify_changed:
        probe_fail = "fast_probe_rejected_exit" in reasons
        if (
            directive == DIR_EXIT
            and not (fast_reverse_confirmed and p1_enabled())
            and not structure_break
            and not probe_fail
        ):
            directive = DIR_HOLD
        reasons.append("classify_change_no_auto_exit")

    if shock_active:
        if directive in {DIR_REDUCE, DIR_EXIT} and not structure_break and not (
            fast_reverse_confirmed and p1_enabled()
        ):
            directive = DIR_PROTECT
            reasons.append("shock_cap_protect")

    # P2 corr/beta: high = hard filter; mid = smaller size; low = BTC risk only.
    if p2_enabled() and corr_bucket:
        reasons.append(f"corr_{corr_bucket.lower()}={corr:.2f}")
        if corr_bucket == CORR_HIGH:
            against = (
                shock_active
                or (coin.state == COIN_UP and breadth.state == BREADTH_RISK_OFF)
                or (direction == SIDE_LONG and breadth.state == BREADTH_RISK_OFF)
                or (coin.state == COIN_DOWN and breadth.state == BREADTH_RISK_ON and entry != ENTRY_FAST_PROBE)
            )
            if against:
                engine, direction, entry = ENGINE_NONE, SIDE_NONE, ENTRY_BLOCKED
                mult, allow_add = 0.0, False
                reasons.append("high_corr_hard_filter")
        elif corr_bucket == CORR_MID and engine != ENGINE_NONE:
            mid_cut = env_float("V5_ORTHO_MID_CORR_SIZE", 0.55)
            mult = min(mult if mult > 0 else 1.0, mid_cut)
            allow_add = False
            reasons.append("mid_corr_tighter_size")
        elif corr_bucket == CORR_LOW:
            reasons.append("low_corr_btc_risk_only")

    from engine.orthogonal.current_entry_gate import evaluate_entry_gate
    gdec = evaluate_entry_gate(
        coin_state=coin.state,
        breadth_state=breadth.state,
        near_4h=near_4h,
        near_8h=near_8h,
        day_1d=day_1d,
        combined=combined_dir,
        btc_quality=btc_quality,
        last_btc_ts=last_btc_ts,
        deteriorating=deteriorating,
        confirmation_source=breadth.confirmation_source,
        confirmation_phase=breadth.confirmation_phase,
        breadth_improving=breadth_improving,
    )
    gate = gdec.gate
    for rc in gdec.reason_codes:
        if rc not in reasons:
            reasons.append(rc)
    if gate == GATE_UNKNOWN:
        engine, direction, entry = ENGINE_NONE, SIDE_NONE, ENTRY_BLOCKED
        allow_add, mult = False, 0.0
        if directive == DIR_HOLD:
            directive = DIR_PROTECT
    elif gate == GATE_BLOCK:
        engine, direction, entry = ENGINE_NONE, SIDE_NONE, ENTRY_BLOCKED
        allow_add, mult = False, 0.0
        if deteriorating and REASON_BREADTH_DETERIORATING not in reasons:
            reasons.append(REASON_BREADTH_DETERIORATING)
    elif gate == GATE_PROBE_ONLY:
        if entry == ENTRY_NORMAL:
            entry = ENTRY_FAST_PROBE
            allow_add = False
            mult = min(mult if mult > 0 else probe_mult, probe_mult)
            reasons.append("gate_downgrade_probe_only")

    if engine == ENGINE_TREND and direction == SIDE_NONE:
        engine = ENGINE_NONE
        entry = ENTRY_BLOCKED
        reasons.append("trend_requires_direction")

    if book is not None and (side or pos_side):
        row = book.tighten(symbol, side or pos_side, directive, batch=batch, reason=";".join(reasons))
        directive = row.directive
        stale = (
            directive == DIR_EXIT
            and "fast_probe_rejected_exit" in str(getattr(row, "reason", "") or "")
            and not (rejected and probe_open)
        )
        if stale:
            book.clear(symbol, side or pos_side, batch=batch)
            directive = DIR_HOLD

    ver = (
        f"{RULE_VERSION}|{int(bar_ts_ms or 0)}|{str(symbol or '').upper()}|"
        f"{coin.state}|{breadth.state}|{shock.state}|{shock.phase}"
    )
    reasons.append(f"ver={RULE_VERSION}")
    return OrthogonalPermission(
        allowed_engine=engine,
        allowed_direction=direction,
        entry_mode=entry,
        max_position_multiplier=float(mult),
        allow_add=bool(allow_add),
        position_directive=directive,
        reason_codes=tuple(reasons),
        state_snapshot_version=ver,
        current_entry_gate=gate,
    )
