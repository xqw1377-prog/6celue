"""Trend exchange leverage vs risk. Never size from leverage.

requested_exchange_leverage is 20/30/50. Position notional is
AllowedLoss / StopDistance. Account effective leverage is separate
and must stay under TrendRiskBudget.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from engine.orthogonal.constants import env_float, env_int, env_truthy, is_btc_symbol

REJECT_LIQ = "SYMBOL_REJECTED_LIQUIDATION_BUFFER"


def min_exchange_leverage() -> int:
    return max(1, env_int("TREND_MIN_EXCHANGE_LEVERAGE", 20))


def global_leverage_cap() -> int:
    return max(min_exchange_leverage(), env_int("TREND_GLOBAL_LEVERAGE_CAP", 50))


def level_exchange_leverage(level: str) -> int:
    lv = str(level or "LOW").upper()
    raw = {
        "LOW": env_int("TREND_LOW_LEVERAGE", 20),
        "MEDIUM": env_int("TREND_MEDIUM_LEVERAGE", 30),
        "HIGH": env_int("TREND_HIGH_LEVERAGE", 50),
    }.get(lv, 20)
    return max(min_exchange_leverage(), min(global_leverage_cap(), int(raw)))


def liq_buffer_ratio() -> float:
    return max(1.0, env_float("TREND_LIQ_BUFFER_RATIO", 2.0))


def slip_buffer() -> float:
    return max(0.0, env_float("TREND_SLIP_BUFFER_PCT", 0.0015))


def fee_buffer() -> float:
    return max(0.0, env_float("TREND_FEE_BUFFER_PCT", 0.0008))


def sizing_equity(default: float = 10_000.0) -> float:
    """Fallback only. Live plans must pass wallet equity; never size from this alone."""
    return max(1.0, env_float("TREND_SIZING_EQUITY", default))


def p0_executable_leverage_cap() -> int:
    """0 = no extra cap. Default 5 while P0 directional guard is on."""
    try:
        from engine.capital_opportunity import p0_trend_leverage_cap

        return max(0, int(p0_trend_leverage_cap() or 0))
    except Exception:
        return 0


def executable_exchange_leverage(level: str) -> int:
    """Leverage that sizing, margin, and the exchange order must share."""
    req = level_exchange_leverage(level)
    cap = p0_executable_leverage_cap()
    if cap > 0:
        return max(1, min(int(req), int(cap)))
    return int(req)


def revalidate_at_execute(
    *,
    plan_equity: float,
    live_equity: float,
    required_margin: float,
    available_balance: float,
    plan_leverage: int,
    live_leverage: int,
) -> tuple[bool, str]:
    """Re-check live wallet and final leverage before persisting or placing."""
    try:
        pe = float(plan_equity or 0.0)
        le = float(live_equity or 0.0)
    except (TypeError, ValueError):
        return False, "EQUITY_UNKNOWN"
    if pe <= 0 or le <= 0:
        return False, "EQUITY_UNKNOWN"
    if le + 1e-9 < pe * 0.90:
        return False, "EQUITY_STALE"
    ok_a, why_a = scale_or_reject_available(
        required_margin=required_margin,
        available=available_balance,
    )
    if not ok_a:
        return False, why_a
    try:
        plan_lev = int(plan_leverage or 0)
        live_lev = int(live_leverage or 0)
    except (TypeError, ValueError):
        return False, "LEVERAGE_UNKNOWN"
    if live_lev > plan_lev:
        return False, f"LEVERAGE_MISMATCH(plan={plan_lev},live={live_lev})"
    return True, "OK"


MIN_AVAILABLE_SCALE = 0.25


def scale_or_reject_available(
    *,
    required_margin: float,
    available: float,
    original_notional: float = 0.0,
    scaled_notional: float = 0.0,
) -> tuple[bool, str]:
    """Keep the planned notional only if margin fits. Else scale; if too small, reject."""
    try:
        need = float(required_margin or 0.0)
        avail = float(available or 0.0)
    except (TypeError, ValueError):
        return False, "AVAILABLE_UNKNOWN"
    if need - 1e-9 > avail:
        return False, "AVAILABLE_SHORT"
    orig = float(original_notional or 0.0)
    scaled = float(scaled_notional if scaled_notional else orig)
    if orig > 0 and scaled + 1e-9 < MIN_AVAILABLE_SCALE * orig:
        return False, "AVAILABLE_SHORT"
    return True, "OK"


def risk_unit() -> float:
    return max(1e-6, env_float("TREND_RISK_UNIT", 0.01))


def account_eff_lev_cap() -> float:
    return max(0.1, env_float("TREND_ACCOUNT_EFF_LEV_CAP", 8.0))


def max_margin_frac() -> float:
    return min(1.0, max(0.05, env_float("TREND_MAX_MARGIN_FRAC", 1.0)))


def mmr_estimate(notional: float) -> float:
    """Conservative isolated MMR proxy. Not the exchange schedule."""
    n = max(0.0, float(notional or 0.0))
    if n >= 250_000:
        return 0.0125
    if n >= 50_000:
        return 0.0065
    if n >= 10_000:
        return 0.005
    return 0.004


@dataclass(frozen=True)
class SizedLeg:
    symbol: str
    role: str
    requested_exchange_leverage: int
    actual_exchange_leverage: int
    position_notional: float
    required_margin: float
    position_leverage: float
    account_effective_leverage_after: float
    hard_stop_distance: float
    liquidation_distance: float
    worst_case_loss: float
    liquidation_buffer_passed: bool
    reject_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def notional_from_risk(*, allowed_loss: float, stop_distance: float) -> float:
    dist = max(1e-6, float(stop_distance or 0.0))
    loss = max(0.0, float(allowed_loss or 0.0))
    return loss / dist


def required_margin(*, notional: float, exchange_leverage: int) -> float:
    lev = max(1, int(exchange_leverage or 1))
    return max(0.0, float(notional or 0.0)) / float(lev)


def position_leverage(*, notional: float, allocated_margin: float) -> float:
    m = max(1e-9, float(allocated_margin or 0.0))
    return max(0.0, float(notional or 0.0)) / m


def account_effective_leverage(*, total_notional: float, equity: float) -> float:
    eq = max(1e-9, float(equity or 0.0))
    return max(0.0, float(total_notional or 0.0)) / eq


def estimated_liq_distance(*, notional: float, allocated_margin: float) -> float:
    """Isolated-style proxy: margin/notional − MMR − fee. Not exchange truth."""
    n = max(1e-9, float(notional or 0.0))
    m = max(0.0, float(allocated_margin or 0.0))
    return max(0.0, (m / n) - mmr_estimate(n) - fee_buffer())


def required_liq_distance(stop_distance: float) -> float:
    return float(stop_distance or 0.0) * liq_buffer_ratio() + slip_buffer() + fee_buffer()


def size_symbol(
    *,
    symbol: str,
    role: str,
    allowed_loss: float,
    stop_distance: float,
    level: str,
    equity: float,
    existing_notional: float = 0.0,
    extra_cluster_notional: float = 0.0,
) -> SizedLeg:
    """Risk first. Never drop exchange leverage below the 20x floor.

    requested_exchange_leverage is the design 20/30/50. Margin and the
    live order use executable_exchange_leverage (P0 cap may be 5).
    """
    req_lev = level_exchange_leverage(level)
    act_lev = executable_exchange_leverage(level)
    stop = max(1e-6, float(stop_distance or 0.012))
    loss = max(0.0, float(allowed_loss or 0.0))
    notional = notional_from_risk(allowed_loss=loss, stop_distance=stop)
    margin = required_margin(notional=notional, exchange_leverage=act_lev)
    need = required_liq_distance(stop)
    liq = estimated_liq_distance(notional=notional, allocated_margin=margin)
    # Widen margin (lower position leverage) instead of cutting exchange leverage.
    if notional > 0 and liq + 1e-12 < need and env_truthy("TREND_ALLOW_MARGIN_WIDEN", "1"):
        # Isolated: liq ≈ margin/notional − mmr − fee. Solve margin for need.
        want_ratio = need + mmr_estimate(notional) + fee_buffer()
        margin = max(margin, notional * want_ratio)
        liq = estimated_liq_distance(notional=notional, allocated_margin=margin)
    passed = bool(notional > 0 and liq + 1e-12 >= need)
    reject = "" if passed else REJECT_LIQ
    if not is_btc_symbol(symbol) and str(role).upper() == "LEADER" and not passed:
        reject = REJECT_LIQ
    total_n = float(existing_notional or 0.0) + float(extra_cluster_notional or 0.0) + (notional if passed else 0.0)
    return SizedLeg(
        symbol=str(symbol).upper(),
        role=str(role or ""),
        requested_exchange_leverage=req_lev,
        actual_exchange_leverage=act_lev,
        position_notional=notional if passed else 0.0,
        required_margin=margin if passed else 0.0,
        position_leverage=position_leverage(notional=notional, allocated_margin=margin) if passed else 0.0,
        account_effective_leverage_after=account_effective_leverage(total_notional=total_n, equity=equity),
        hard_stop_distance=stop,
        liquidation_distance=liq,
        worst_case_loss=loss if passed else 0.0,
        liquidation_buffer_passed=passed,
        reject_reason=reject,
    )


def cluster_conserved(
    *,
    worst_case_losses: list[float],
    slip_reserve: float,
    fee_reserve: float,
    trend_risk_budget: float,
    total_margin: float,
    available_balance: float,
    account_eff_lev: float,
    account_eff_lev_cap: float,
) -> tuple[bool, str]:
    worst = sum(max(0.0, float(x or 0.0)) for x in worst_case_losses) + max(0.0, slip_reserve) + max(0.0, fee_reserve)
    if worst - 1e-9 > float(trend_risk_budget or 0.0):
        return False, "CLUSTER_WORST_CASE_EXCEEDS_BUDGET"
    if float(total_margin or 0.0) - 1e-9 > float(available_balance or 0.0):
        return False, "CLUSTER_MARGIN_EXCEEDS_AVAILABLE"
    if float(account_eff_lev or 0.0) - 1e-9 > float(account_eff_lev_cap or 1e9):
        return False, "ACCOUNT_EFFECTIVE_LEVERAGE_CAP"
    return True, "OK"
