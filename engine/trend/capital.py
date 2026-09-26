"""Trend capital: independent risk budget, not account-equity % and not MR sizing."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from engine.trend.mandate import TrendMandate
from engine.trend.ranker import RankedCoin

STAGE_FAST = "FAST_ENTRY"
STAGE_FOLLOW = "FOLLOW_THROUGH"
STAGE_PULLBACK = "FIRST_PULLBACK"
TREND_STAGES = frozenset({STAGE_FAST, STAGE_FOLLOW, STAGE_PULLBACK})
CLUSTER_ID = "MARKET_TREND_CLUSTER"


def intent_signal_id(symbol: str, event_id: str, stage: str, side: str) -> str:
    return f"{str(symbol).upper()}|TREND|{event_id}|{stage}|{str(side).upper()}"

# Share of the *level's allowed* budget used at each capital stage.
STAGE_FRAC = {
    "LOW": {STAGE_FAST: 1.00},
    "MEDIUM": {STAGE_FAST: 0.70, STAGE_FOLLOW: 1.00},
    "HIGH": {STAGE_FAST: 0.50, STAGE_FOLLOW: 0.80, STAGE_PULLBACK: 1.00},
}

ROLE_WEIGHTS = {
    "LOW": {"ANCHOR": 0.70, "CORE": 0.30, "LEADER": 0.30},
    "MEDIUM": {"ANCHOR": 0.45, "CORE": 0.30, "LEADER": 0.25},
    "HIGH": {"ANCHOR": 0.35, "CORE": 0.25, "LEADER": 0.25},
}
HIGH_LEADER2 = 0.15


@dataclass(frozen=True)
class TrendLeg:
    symbol: str
    role: str
    side: str
    stage: str
    risk_share: float
    risk_budget_used: float
    invalidation_pct: float
    score: float
    requested_exchange_leverage: int = 0
    actual_exchange_leverage: int = 0
    position_notional: float = 0.0
    required_margin: float = 0.0
    position_leverage: float = 0.0
    account_effective_leverage_after: float = 0.0
    hard_stop_distance: float = 0.0
    liquidation_distance: float = 0.0
    worst_case_loss: float = 0.0
    liquidation_buffer_passed: bool = True
    reject_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def stage_budget_frac(level: str, stage: str) -> float:
    lv = str(level or "LOW").upper()
    return float(STAGE_FRAC.get(lv, STAGE_FRAC["LOW"]).get(stage, 0.0))


def allowed_stage(level: str, stage: str) -> bool:
    return stage_budget_frac(level, stage) > 0


def role_weights(level: str, basket: list[RankedCoin]) -> dict[str, float]:
    lv = str(level or "LOW").upper()
    base = dict(ROLE_WEIGHTS.get(lv, ROLE_WEIGHTS["LOW"]))
    raw: dict[str, float] = {}
    leaders = [c for c in basket if c.role == "LEADER"]
    for i, c in enumerate(basket):
        if lv == "HIGH" and c.role == "LEADER" and i == len(basket) - 1 and len(leaders) >= 2:
            raw[c.symbol] = HIGH_LEADER2
        else:
            raw[c.symbol] = float(base.get(c.role, 0.20))
    s = sum(raw.values()) or 1.0
    return {k: v / s for k, v in raw.items()}


def build_legs(
    basket: list[RankedCoin],
    mandate: TrendMandate,
    *,
    stage: str = STAGE_FAST,
    invalidation_pct: float = 0.012,
) -> list[TrendLeg]:
    if not allowed_stage(mandate.trend_level, stage):
        return []
    frac = stage_budget_frac(mandate.trend_level, stage)
    used = float(mandate.risk_budget_multiplier) * frac
    weights = role_weights(mandate.trend_level, basket)
    inv = max(0.004, float(invalidation_pct or 0.012))
    legs: list[TrendLeg] = []
    for c in basket:
        w = float(weights.get(c.symbol, 0.0))
        if w <= 0:
            continue
        legs.append(
            TrendLeg(
                symbol=c.symbol,
                role=c.role,
                side=mandate.direction,
                stage=stage,
                risk_share=w,
                risk_budget_used=used * w,
                invalidation_pct=inv,
                score=c.score,
            )
        )
    return legs


def position_qty(*, allocated_risk_usd: float, price: float, invalidation_pct: float) -> float:
    """qty = risk / (price * invalidation). Leverage is a margin cap, not size."""
    px = float(price or 0.0)
    dist = px * max(1e-6, float(invalidation_pct or 0.012))
    if px <= 0 or dist <= 0 or allocated_risk_usd <= 0:
        return 0.0
    return float(allocated_risk_usd) / dist


def _copy_leg(lg: TrendLeg, **kw: Any) -> TrendLeg:
    d = asdict(lg)
    d.update(kw)
    return TrendLeg(**d)


def apply_leg_sizing(
    legs: list[TrendLeg],
    mandate: TrendMandate,
    *,
    equity: float | None = None,
    available_balance: float | None = None,
    existing_notional: float = 0.0,
) -> tuple[list[TrendLeg], list[TrendLeg], str]:
    """Risk-first size against the live wallet. Missing equity is fail-closed."""
    from engine.trend.leverage import (
        REJECT_LIQ,
        account_eff_lev_cap,
        account_effective_leverage,
        cluster_conserved,
        fee_buffer,
        max_margin_frac,
        risk_unit,
        scale_or_reject_available,
        size_symbol,
        slip_buffer,
    )

    try:
        eq = float(equity) if equity is not None else 0.0
    except (TypeError, ValueError):
        eq = 0.0
    if eq <= 0:
        rejected = [_copy_leg(lg, reject_reason="EQUITY_UNKNOWN") for lg in legs]
        return [], rejected, "EQUITY_UNKNOWN"
    remain_margin = float(available_balance if available_balance is not None else eq * max_margin_frac())
    if remain_margin < 0:
        rejected = [_copy_leg(lg, reject_reason="AVAILABLE_UNKNOWN") for lg in legs]
        return [], rejected, "AVAILABLE_UNKNOWN"
    unit = risk_unit()
    budget_usd = eq * unit * max(0.0, float(mandate.risk_budget_multiplier or 0.0))
    kept: list[TrendLeg] = []
    rejected: list[TrendLeg] = []
    running_n = float(existing_notional or 0.0)
    reserve_rate = slip_buffer() + fee_buffer()
    for lg in legs:
        stop = float(lg.invalidation_pct or 0.012)
        gross = eq * unit * max(0.0, float(lg.risk_budget_used or 0.0))
        loss = gross / (1.0 + reserve_rate / max(stop, 1e-6))
        sz = size_symbol(
            symbol=lg.symbol,
            role=lg.role,
            allowed_loss=loss,
            stop_distance=stop,
            level=mandate.trend_level,
            equity=eq,
            existing_notional=running_n,
        )
        orig_n = float(sz.position_notional or 0.0)
        orig_m = float(sz.required_margin or 0.0)
        if orig_m - 1e-9 > remain_margin:
            scale = max(0.0, remain_margin / max(orig_m, 1e-9))
            if scale < 0.25:
                rejected.append(_copy_leg(lg, reject_reason="AVAILABLE_SHORT"))
                continue
            sz = size_symbol(
                symbol=lg.symbol,
                role=lg.role,
                allowed_loss=loss * scale,
                stop_distance=stop,
                level=mandate.trend_level,
                equity=eq,
                existing_notional=running_n,
            )
            ok_a, why_a = scale_or_reject_available(
                required_margin=sz.required_margin,
                available=remain_margin,
                original_notional=orig_n,
                scaled_notional=sz.position_notional,
            )
            if not ok_a:
                rejected.append(_copy_leg(lg, reject_reason=why_a))
                continue
        row = _copy_leg(
            lg,
            requested_exchange_leverage=sz.requested_exchange_leverage,
            actual_exchange_leverage=sz.actual_exchange_leverage,
            position_notional=sz.position_notional,
            required_margin=sz.required_margin,
            position_leverage=sz.position_leverage,
            account_effective_leverage_after=sz.account_effective_leverage_after,
            hard_stop_distance=sz.hard_stop_distance,
            liquidation_distance=sz.liquidation_distance,
            worst_case_loss=sz.worst_case_loss,
            liquidation_buffer_passed=sz.liquidation_buffer_passed,
            reject_reason=sz.reject_reason,
        )
        if not sz.liquidation_buffer_passed or sz.reject_reason:
            rejected.append(_copy_leg(row, reject_reason=sz.reject_reason or REJECT_LIQ))
            continue
        kept.append(row)
        running_n += float(sz.position_notional or 0.0)
        remain_margin = max(0.0, remain_margin - float(sz.required_margin or 0.0))

    # Drop weakest (leaders first) until the cluster conserves.
    def _cluster_ok(rows: list[TrendLeg]) -> tuple[bool, str]:
        worst = [float(x.worst_case_loss or 0.0) for x in rows]
        notionals = sum(float(x.position_notional or 0.0) for x in rows) + float(existing_notional or 0.0)
        margins = sum(float(x.required_margin or 0.0) for x in rows)
        return cluster_conserved(
            worst_case_losses=worst,
            slip_reserve=notionals * slip_buffer(),
            fee_reserve=notionals * fee_buffer(),
            trend_risk_budget=budget_usd,
            total_margin=margins,
            available_balance=float(available_balance if available_balance is not None else eq * max_margin_frac()),
            account_eff_lev=account_effective_leverage(total_notional=notionals, equity=eq),
            account_eff_lev_cap=account_eff_lev_cap(),
        )

    cluster_why = "OK"
    while kept:
        ok, cluster_why = _cluster_ok(kept)
        if ok:
            break
        victims = [x for x in kept if x.role == "LEADER"] or [x for x in kept if x.role == "CORE"]
        if not victims:
            break
        drop = victims[-1]
        kept = [x for x in kept if x.symbol != drop.symbol]
        rejected.append(_copy_leg(drop, reject_reason=cluster_why, liquidation_buffer_passed=False))
    if kept:
        ok, cluster_why = _cluster_ok(kept)
        if not ok:
            rejected.extend(
                [_copy_leg(x, reject_reason=cluster_why, liquidation_buffer_passed=False) for x in kept]
            )
            return [], rejected, cluster_why
    return kept, rejected, cluster_why if kept else (rejected[0].reject_reason if rejected else "no_legs")
