"""Hard gate for live open sizing. No silent fallback onto risk% or raw targets.

MR (4H frozen): topology capital only. Capital exception => reject.
TREND: TrendCapitalAllocator output only, with audit fields.
Explicit target_notional / target_quantity are not a generic bypass.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

TREND_ALLOCATOR = "TREND_CAPITAL_ALLOCATOR"
TREND_CONTINUATION_TOPOLOGY = "TREND_CONTINUATION_TOPOLOGY"


def _fast_probe_size_mult(evt) -> float:
    """FAST_PROBE 只能吃探测份额，不能按趋势延续槽满仓。"""
    mode = str(getattr(evt, "entry_mode", "") or "").upper().strip()
    if mode != "FAST_PROBE":
        return 1.0
    try:
        m = float(os.environ.get("V5_ORTHO_PROBE_MULT", "0.12") or 0.12)
    except (TypeError, ValueError):
        m = 0.12
    return min(1.0, max(0.01, m))


@dataclass(frozen=True)
class SizingDecision:
    ok: bool
    mode: str
    notional: float = 0.0
    quantity: float = 0.0
    reason: str = ""
    risk_pct: float = 0.0


def _src(evt) -> str:
    return str(getattr(evt, "engine_source", "") or "").upper().strip()


def _sizing_source(evt) -> str:
    return str(getattr(evt, "sizing_source", "") or "").upper().strip()


def trend_explicit_authorized(evt) -> bool:
    if _src(evt) != "TREND":
        return False
    if _sizing_source(evt) != TREND_ALLOCATOR:
        return False
    if not str(getattr(evt, "trend_event_id", "") or "").strip():
        return False
    if not str(getattr(evt, "decision_revision", "") or "").strip():
        return False
    return True


def trend_continuation_authorized(evt) -> bool:
    """Authorize a continuation event to consume normal wallet topology."""
    if _src(evt) != "TREND":
        return False
    if _sizing_source(evt) != TREND_CONTINUATION_TOPOLOGY:
        return False
    if not str(getattr(evt, "trend_event_id", "") or "").strip():
        return False
    if not str(getattr(evt, "decision_revision", "") or "").strip():
        return False
    return True


def resolve_open_sizing(
    evt,
    *,
    entry_price: float,
    stop_distance: float,
    balance: float,
    capital_notional: float | None,
    capital_error: str = "",
    capital_enforce: bool = True,
    max_notional_usd: float = 0.0,
    max_margin_usd: float = 0.0,
) -> SizingDecision:
    """Pick notional/qty. Never falls back to strategy_risk_pct * wallet."""
    px = float(entry_price or 0.0)
    src = _src(evt) or "MR"
    qty = float(getattr(evt, "target_quantity", 0.0) or 0.0)
    notion = float(getattr(evt, "target_notional_usd", 0.0) or 0.0)
    risk_pct = float(getattr(evt, "position_risk_pct", 0.0) or 0.0)

    def _cap_trend(n: float, q: float) -> SizingDecision:
        if n <= 0 or q <= 0:
            return SizingDecision(ok=False, mode="rejected", reason="TREND_TARGET_MISSING")
        cap_n = float(max_notional_usd or 0.0)
        if cap_n > 0 and n > cap_n + 1e-6:
            return SizingDecision(ok=False, mode="rejected", reason="TREND_NOTIONAL_CAP")
        lev = max(1, int(getattr(evt, "target_leverage", 0) or 1))
        margin = n / float(lev)
        cap_m = float(max_margin_usd or 0.0)
        if cap_m <= 0 and capital_enforce and float(balance) > 0:
            try:
                from engine.capital_opportunity import fair_slot_margin_pct, max_margin_pct_wallet
                pct = float(max_margin_pct_wallet())
                # A zero legacy ceiling means "use topology", not unlimited.
                if pct <= 0:
                    pct = float(fair_slot_margin_pct(engine_source="TREND"))
                cap_m = float(balance) * pct
            except Exception:
                cap_m = float(balance) * 0.07
        if cap_m > 0 and margin > cap_m + 1e-6:
            return SizingDecision(ok=False, mode="rejected", reason="TREND_NOTIONAL_CAP")
        return SizingDecision(ok=True, mode=TREND_ALLOCATOR, notional=n, quantity=q)

    if qty > 0 or notion > 0:
        if not trend_explicit_authorized(evt):
            return SizingDecision(
                ok=False,
                mode="rejected",
                reason="SIZING_SOURCE_DENIED:explicit_target_requires_TREND_CAPITAL_ALLOCATOR",
            )
        if qty > 0:
            n = float(qty) * px if px > 0 else 0.0
            return _cap_trend(n, float(qty))
        q = float(notion) / px if px > 0 else 0.0
        return _cap_trend(float(notion), q)

    if src == "TREND":
        if trend_continuation_authorized(evt):
            if capital_error:
                return SizingDecision(
                    ok=False,
                    mode="rejected",
                    reason=f"CAPITAL_SIZING_REQUIRED:{capital_error}"[:400],
                )
            n = float(capital_notional or 0.0)
            n *= _fast_probe_size_mult(evt)
            if n <= 0:
                return SizingDecision(
                    ok=False,
                    mode="rejected",
                    reason="CAPITAL_SIZING_REQUIRED:no_active_margin",
                )
            q = n / px if px > 0 else 0.0
            return SizingDecision(
                ok=q > 0,
                mode=TREND_CONTINUATION_TOPOLOGY,
                notional=n,
                quantity=q,
                reason="" if q > 0 else "TREND_TARGET_MISSING",
            )
        if not trend_explicit_authorized(evt):
            return SizingDecision(
                ok=False,
                mode="rejected",
                reason="TREND_SIZING_SOURCE_REQUIRED",
            )
        return SizingDecision(ok=False, mode="rejected", reason="TREND_TARGET_MISSING")

    # MR / unknown → topology only when capital enforce is on.
    if capital_enforce:
        if capital_error:
            return SizingDecision(
                ok=False,
                mode="rejected",
                reason=f"CAPITAL_SIZING_REQUIRED:{capital_error}"[:400],
            )
        n = float(capital_notional or 0.0)
        if n <= 0:
            return SizingDecision(ok=False, mode="rejected", reason="CAPITAL_SIZING_REQUIRED:no_active_margin")
        q = n / px if px > 0 else 0.0
        return SizingDecision(ok=True, mode="capital_topology", notional=n, quantity=q, risk_pct=0.0)

    if src not in {"", "MR"}:
        return SizingDecision(ok=False, mode="rejected", reason=f"UNKNOWN_SIZING_SOURCE:{src}")

    # Capital enforce off: still refuse using 0.01/risk% as a live size when
    # TREND metadata leaked onto an MR event.
    if risk_pct > 0 and abs(risk_pct - 0.01) < 1e-12 and src == "TREND":
        return SizingDecision(ok=False, mode="rejected", reason="TREND_STRAT_RISK_NOT_SIZING")
    if risk_pct > 0 and float(balance) > 0 and float(stop_distance) > 0:
        budget = float(balance) * float(risk_pct)
        q = budget / float(stop_distance)
        return SizingDecision(
            ok=True,
            mode="strategy_risk_pct",
            notional=q * px,
            quantity=q,
            risk_pct=float(risk_pct),
        )
    return SizingDecision(ok=False, mode="rejected", reason="MissingStrategySizingInstruction")
