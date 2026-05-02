"""
V5 Decision Chain - Offline Implementation

Decision Chain: Market Regime -> 4H Trigger -> VPE Classification -> Exhaustion Recheck -> Reverse Eligibility Check -> Risk/Execution Veto
Four actions: OPEN_REVERSE, SLEEP_REVERSE, WAIT_CONFIRM, RECHECK_REVERSE

No OPEN_FOLLOW
"""

from __future__ import annotations
from enum import Enum
from typing import Optional
from dataclasses import dataclass, field


class MarketRegime(Enum):
    RANGE = "RANGE"
    TREND = "TREND"
    EXHAUSTION = "EXHAUSTION"


class EdgeTouchType(Enum):
    HIGH = "HIGH"
    LOW = "LOW"
    NONE = "NONE"


class VPEDecision(Enum):
    OPEN_REVERSE = "OPEN_REVERSE"
    SLEEP_REVERSE = "SLEEP_REVERSE"
    WAIT_CONFIRM = "WAIT_CONFIRM"
    RECHECK_REVERSE = "RECHECK_REVERSE"
    NO_SIGNAL = "NO_SIGNAL"


class ExhaustionState(Enum):
    NONE = "NONE"
    RECHECK_REVERSE = "RECHECK_REVERSE"


class ReverseEligibility(Enum):
    ELIGIBLE = "ELIGIBLE"
    INELIGIBLE = "INELIGIBLE"


class ExecutionVeto(Enum):
    ALLOW = "ALLOW"
    VETO_BTC_CONFLICT = "VETO_BTC_CONFLICT"
    VETO_DUPLICATE_OPEN = "VETO_DUPLICATE_OPEN"
    VETO_COOLDOWN = "VETO_COOLDOWN"
    VETO_OMEGA_RANGE = "VETO_OMEGA_RANGE"
    VETO_EXCHANGE_SAFETY = "VETO_EXCHANGE_SAFETY"


@dataclass
class DecisionContext:
    coin: str = ""
    bar_idx: int = 0
    regime: MarketRegime = MarketRegime.RANGE
    edge_touch: EdgeTouchType = EdgeTouchType.NONE
    edge_distance: float = 0.0
    vpe_decision: VPEDecision = VPEDecision.NO_SIGNAL
    vpe_reason: str = ""
    v_ratio: float = 0.0
    k_ratio: float = 0.0
    e_ratio: float = 0.0
    exhaustion: ExhaustionState = ExhaustionState.NONE
    reverse_eligibility: ReverseEligibility = ReverseEligibility.INELIGIBLE
    veto: ExecutionVeto = ExecutionVeto.ALLOW
    veto_reason: str = ""
    final_action: Optional[str] = None
    diagnostics: dict = field(default_factory=dict)


@dataclass
class VPEThresholds:
    v_rev_min: float = 1.2
    k_rev_max: float = 0.8
    e_rev_max: float = 0.8
    k_trend_min: float = 1.4
    e_trend_min: float = 1.4
    v_vac_max: float = 0.7
    k_vac_min: float = 1.5
    e_vac_min: float = 1.5


DEFAULT_VPE_THRESHOLDS = VPEThresholds()
print(f"[MODULE_LOAD] DEFAULT v_rev_min={DEFAULT_VPE_THRESHOLDS.v_rev_min}, id={id(DEFAULT_VPE_THRESHOLDS)}")


def classify_regime(turn_ratio_20: float, turnover_surge_consec: int, k_ratio: float, e_ratio: float) -> MarketRegime:
    if turn_ratio_20 >= 1.3 and turnover_surge_consec >= 3:
        return MarketRegime.EXHAUSTION
    if k_ratio >= 1.5 and e_ratio >= 1.5:
        return MarketRegime.TREND
    return MarketRegime.RANGE


def check_edge_touch(close: float, h_max_4h: float, l_min_4h: float, edge_thr: float) -> tuple[EdgeTouchType, float]:
    if h_max_4h <= 0 or l_min_4h <= 0:
        return EdgeTouchType.NONE, 0.0
    dist_to_high = (h_max_4h - close) / h_max_4h
    dist_to_low = (close - l_min_4h) / l_min_4h
    if dist_to_high <= edge_thr:
        return EdgeTouchType.HIGH, dist_to_high
    if dist_to_low <= edge_thr:
        return EdgeTouchType.LOW, dist_to_low
    return EdgeTouchType.NONE, 0.0


def classify_vpe(
    touch: EdgeTouchType,
    v_ratio: float,
    k_ratio: float,
    e_ratio: float,
    thresholds,
    surge_active: bool = False,
    is_up_bar: bool = False,
    is_down_bar: bool = False,
) -> tuple[VPEDecision, str]:
    if thresholds is None:
        thresholds = DEFAULT_VPE_THRESHOLDS
    
    if touch == EdgeTouchType.NONE:
        return VPEDecision.NO_SIGNAL, ""
    
    if touch == EdgeTouchType.HIGH:
        if v_ratio >= thresholds.v_rev_min and k_ratio <= thresholds.k_rev_max and e_ratio <= thresholds.e_rev_max:
            return VPEDecision.OPEN_REVERSE, "VPE_REVERSE_OK_SHORT"
        if (k_ratio >= thresholds.k_trend_min and e_ratio >= thresholds.e_trend_min) or (surge_active and is_up_bar):
            return VPEDecision.SLEEP_REVERSE, f"VPE_TREND_EXPANSION: SHORT blocked (v={v_ratio:.2f} k={k_ratio:.2f} e={e_ratio:.2f})"
        if v_ratio <= thresholds.v_vac_max and k_ratio >= thresholds.k_vac_min and e_ratio >= thresholds.e_vac_min:
            return VPEDecision.WAIT_CONFIRM, f"VPE_VACUUM: wait_confirm (v={v_ratio:.2f} k={k_ratio:.2f} e={e_ratio:.2f})"
    
    if touch == EdgeTouchType.LOW:
        if v_ratio >= thresholds.v_rev_min and k_ratio <= thresholds.k_rev_max and e_ratio <= thresholds.e_rev_max:
            return VPEDecision.OPEN_REVERSE, "VPE_REVERSE_OK_LONG"
        if (k_ratio >= thresholds.k_trend_min and e_ratio >= thresholds.e_trend_min) or (surge_active and is_down_bar):
            return VPEDecision.SLEEP_REVERSE, f"VPE_TREND_EXPANSION: LONG blocked (v={v_ratio:.2f} k={k_ratio:.2f} e={e_ratio:.2f})"
        if v_ratio <= thresholds.v_vac_max and k_ratio >= thresholds.k_vac_min and e_ratio >= thresholds.e_vac_min:
            return VPEDecision.WAIT_CONFIRM, f"VPE_VACUUM: wait_confirm (v={v_ratio:.2f} k={k_ratio:.2f} e={e_ratio:.2f})"
    
    return VPEDecision.SLEEP_REVERSE, "VPE_NO_MATCH"


def _classify_vpe_simple(
    touch: EdgeTouchType,
    v_ratio: float,
    k_ratio: float,
    e_ratio: float,
    v_rev_min: float,
    k_rev_max: float,
    e_rev_max: float,
    k_trend_min: float,
    e_trend_min: float,
    v_vac_max: float,
    k_vac_min: float,
    e_vac_min: float,
    surge_active: bool = False,
    is_up_bar: bool = False,
    is_down_bar: bool = False,
) -> tuple[VPEDecision, str]:
    if touch == EdgeTouchType.NONE:
        return VPEDecision.NO_SIGNAL, ""
    
    if touch == EdgeTouchType.HIGH:
        if v_ratio >= v_rev_min and k_ratio <= k_rev_max and e_ratio <= e_rev_max:
            return VPEDecision.OPEN_REVERSE, "VPE_REVERSE_OK_SHORT"
        if (k_ratio >= k_trend_min and e_ratio >= e_trend_min) or (surge_active and is_up_bar):
            return VPEDecision.SLEEP_REVERSE, f"VPE_TREND_EXPANSION: SHORT blocked (v={v_ratio:.2f} k={k_ratio:.2f} e={e_ratio:.2f})"
        if v_ratio <= v_vac_max and k_ratio >= k_vac_min and e_ratio >= e_vac_min:
            return VPEDecision.WAIT_CONFIRM, f"VPE_VACUUM: wait_confirm (v={v_ratio:.2f} k={k_ratio:.2f} e={e_ratio:.2f})"
    
    if touch == EdgeTouchType.LOW:
        if v_ratio >= v_rev_min and k_ratio <= k_rev_max and e_ratio <= e_rev_max:
            return VPEDecision.OPEN_REVERSE, "VPE_REVERSE_OK_LONG"
        if (k_ratio >= k_trend_min and e_ratio >= e_trend_min) or (surge_active and is_down_bar):
            return VPEDecision.SLEEP_REVERSE, f"VPE_TREND_EXPANSION: LONG blocked (v={v_ratio:.2f} k={k_ratio:.2f} e={e_ratio:.2f})"
        if v_ratio <= v_vac_max and k_ratio >= k_vac_min and e_ratio >= e_vac_min:
            return VPEDecision.WAIT_CONFIRM, f"VPE_VACUUM: wait_confirm (v={v_ratio:.2f} k={k_ratio:.2f} e={e_ratio:.2f})"
    
    return VPEDecision.SLEEP_REVERSE, "VPE_NO_MATCH"


def check_exhaustion(v_ratio: float, k_ratio: float, e_ratio: float, v_vac_max: float = 0.7, k_vac_min: float = 1.5, e_vac_min: float = 1.5) -> ExhaustionState:
    if v_ratio <= v_vac_max and k_ratio >= k_vac_min and e_ratio >= e_vac_min:
        return ExhaustionState.RECHECK_REVERSE
    return ExhaustionState.NONE


def check_reverse_eligibility(vpe_decision: VPEDecision, exhaustion: ExhaustionState, last_exit_bar: int, current_bar: int, cooldown_bars: int = 20) -> ReverseEligibility:
    if last_exit_bar > 0 and (current_bar - last_exit_bar) < cooldown_bars:
        return ReverseEligibility.INELIGIBLE
    if vpe_decision in (VPEDecision.RECHECK_REVERSE, VPEDecision.OPEN_REVERSE):
        return ReverseEligibility.ELIGIBLE
    if exhaustion == ExhaustionState.RECHECK_REVERSE:
        return ReverseEligibility.ELIGIBLE
    return ReverseEligibility.INELIGIBLE


def check_execution_veto(
    btc_direction: str,
    target_direction: str,
    omega: float,
    omega_low: float,
    omega_high: float,
    duplicate_check: bool = False,
    cooldown_active: bool = False,
) -> tuple[ExecutionVeto, str]:
    if duplicate_check:
        return ExecutionVeto.VETO_DUPLICATE_OPEN, "Duplicate position"
    if cooldown_active:
        return ExecutionVeto.VETO_COOLDOWN, "Cooldown active"
    if omega < omega_low:
        return ExecutionVeto.VETO_OMEGA_RANGE, f"Omega below {omega_low}"
    if omega_high < 900.0 and omega >= omega_high:
        return ExecutionVeto.VETO_OMEGA_RANGE, f"Omega above {omega_high}"
    if btc_direction and target_direction:
        btc_is_bullish = btc_direction in {"STRONG_BULLISH", "BULLISH"}
        btc_is_bearish = btc_direction in {"STRONG_BEARISH", "BEARISH"}
        if target_direction == "SHORT" and btc_is_bullish:
            return ExecutionVeto.VETO_BTC_CONFLICT, "BTC bullish blocks SHORT"
        if target_direction == "LONG" and btc_is_bearish:
            return ExecutionVeto.VETO_BTC_CONFLICT, "BTC bearish blocks LONG"
    return ExecutionVeto.ALLOW, ""


def run_decision_chain(
    coin: str,
    bar_idx: int,
    close: float,
    h_max_4h: float,
    l_min_4h: float,
    edge_thr: float,
    v_ratio: float,
    k_ratio: float,
    e_ratio: float,
    turn_ratio_20: float,
    turnover_surge_consec: int,
    last_exit_bar: int,
    cooldown_bars: int,
    is_up_bar: bool,
    is_down_bar: bool,
    btc_direction: str = "",
    omega: float = 0.0,
    omega_low: float = 0.5,
    omega_high: float = 3.0,
    thresholds: VPEThresholds | None = None,
    v_rev_min: float = 1.2,
    k_rev_max: float = 0.8,
    e_rev_max: float = 0.8,
    k_trend_min: float = 1.4,
    e_trend_min: float = 1.4,
    v_vac_max: float = 0.7,
    k_vac_min: float = 1.5,
    e_vac_min: float = 1.5,
    duplicate_check: bool = False,
    cooldown_active: bool = False,
) -> DecisionContext:
    if thresholds is not None:
        v_rev_min = float(getattr(thresholds, "v_rev_min", v_rev_min))
        k_rev_max = float(getattr(thresholds, "k_rev_max", k_rev_max))
        e_rev_max = float(getattr(thresholds, "e_rev_max", e_rev_max))
        k_trend_min = float(getattr(thresholds, "k_trend_min", k_trend_min))
        e_trend_min = float(getattr(thresholds, "e_trend_min", e_trend_min))
        v_vac_max = float(getattr(thresholds, "v_vac_max", v_vac_max))
        k_vac_min = float(getattr(thresholds, "k_vac_min", k_vac_min))
        e_vac_min = float(getattr(thresholds, "e_vac_min", e_vac_min))

    # FIX: Use passed parameters directly
    if bar_idx < 3:
        print(f"[DC_CALL] v_rev_min={v_rev_min:.2f}, k_rev_max={k_rev_max:.2f}")
    
    ctx = DecisionContext(coin=coin, bar_idx=bar_idx)
    
    ctx.regime = classify_regime(turn_ratio_20, turnover_surge_consec, k_ratio, e_ratio)
    ctx.edge_touch, ctx.edge_distance = check_edge_touch(close, h_max_4h, l_min_4h, edge_thr)
    
    if ctx.edge_touch == EdgeTouchType.NONE:
        ctx.final_action = None
        return ctx
    
    surge_active = turn_ratio_20 >= 1.2 and turnover_surge_consec >= 2
    ctx.vpe_decision, ctx.vpe_reason = _classify_vpe_simple(
        ctx.edge_touch, v_ratio, k_ratio, e_ratio, v_rev_min, k_rev_max, e_rev_max, k_trend_min, e_trend_min, v_vac_max, k_vac_min, e_vac_min, surge_active, is_up_bar, is_down_bar
    )
    ctx.v_ratio = v_ratio
    ctx.k_ratio = k_ratio
    ctx.e_ratio = e_ratio
    
    ctx.exhaustion = check_exhaustion(v_ratio, k_ratio, e_ratio, v_vac_max, k_vac_min, e_vac_min)
    ctx.reverse_eligibility = check_reverse_eligibility(ctx.vpe_decision, ctx.exhaustion, last_exit_bar, bar_idx, cooldown_bars)
    
    if ctx.vpe_decision == VPEDecision.OPEN_REVERSE or ctx.exhaustion == ExhaustionState.RECHECK_REVERSE:
        target_direction = "SHORT" if ctx.edge_touch == EdgeTouchType.HIGH else "LONG"
        ctx.veto, ctx.veto_reason = check_execution_veto(
            btc_direction, target_direction, omega, omega_low, omega_high, duplicate_check, cooldown_active
        )
    else:
        ctx.veto = ExecutionVeto.ALLOW
    
    if ctx.veto != ExecutionVeto.ALLOW:
        ctx.final_action = None
    elif ctx.vpe_decision == VPEDecision.OPEN_REVERSE and ctx.reverse_eligibility == ReverseEligibility.ELIGIBLE:
        ctx.final_action = "OPEN_REVERSE"
    elif ctx.vpe_decision == VPEDecision.SLEEP_REVERSE:
        ctx.final_action = "SLEEP_REVERSE"
    elif ctx.vpe_decision == VPEDecision.WAIT_CONFIRM:
        ctx.final_action = "WAIT_CONFIRM"
    elif ctx.exhaustion == ExhaustionState.RECHECK_REVERSE:
        ctx.final_action = "RECHECK_REVERSE"
    else:
        ctx.final_action = None
    
    return ctx


def decision_chain_for_backtest(
    bar_idx: int,
    close: float,
    h_max_4h: float,
    l_min_4h: float,
    edge_thr: float,
    v_ratio: float,
    k_ratio: float,
    e_ratio: float,
    turn_ratio_20: float,
    turnover_surge_consec: int,
    last_exit_bar: int,
    cooldown_bars: int,
    omega: float,
    omega_low: float,
    omega_high: float,
    config: dict,
) -> tuple[Optional[str], dict]:
    is_up_bar = close >= 0
    is_down_bar = close < 0
    
    thresholds = VPEThresholds(
        v_rev_min=float(config.get("v_rev_min", 1.2)),
        k_rev_max=float(config.get("k_rev_max", 0.8)),
        e_rev_max=float(config.get("e_rev_max", 0.8)),
        k_trend_min=float(config.get("k_trend_min", 1.4)),
        e_trend_min=float(config.get("e_trend_min", 1.4)),
        v_vac_max=float(config.get("v_vac_max", 0.7)),
        k_vac_min=float(config.get("k_vac_min", 1.5)),
        e_vac_min=float(config.get("e_vac_min", 1.5)),
    )
    
    ctx = run_decision_chain(
        coin="", bar_idx=bar_idx, close=close, h_max_4h=h_max_4h, l_min_4h=l_min_4h,
        edge_thr=edge_thr, v_ratio=v_ratio, k_ratio=k_ratio, e_ratio=e_ratio,
        turn_ratio_20=turn_ratio_20, turnover_surge_consec=turnover_surge_consec,
        last_exit_bar=last_exit_bar, cooldown_bars=cooldown_bars,
        is_up_bar=is_up_bar, is_down_bar=is_down_bar,
        omega=omega, omega_low=omega_low, omega_high=omega_high,
        thresholds=thresholds,
    )
    
    return ctx.final_action, {
        "regime": ctx.regime.value,
        "edge_touch": ctx.edge_touch.value,
        "vpe_decision": ctx.vpe_decision.value,
        "exhaustion": ctx.exhaustion.value,
        "reverse_eligibility": ctx.reverse_eligibility.value,
        "veto": ctx.veto.value,
        "final_action": ctx.final_action,
    }


def log_decision_chain(ctx: DecisionContext) -> str:
    return (
        f"[DecisionChain] {ctx.coin} bar={ctx.bar_idx} | "
        f"regime={ctx.regime.value} | touch={ctx.edge_touch.value} | "
        f"vpe={ctx.vpe_decision.value} ({ctx.vpe_reason}) | "
        f"exhaustion={ctx.exhaustion.value} | eligibility={ctx.reverse_eligibility.value} | "
        f"veto={ctx.veto.value} ({ctx.veto_reason}) | action={ctx.final_action}"
    )
