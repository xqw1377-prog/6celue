"""Trend entry / add / hold / exit / protection policies. No MR rules."""
from __future__ import annotations

from engine.trend.capital import STAGE_FAST, STAGE_FOLLOW, STAGE_PULLBACK, allowed_stage
from engine.trend.mandate import TrendMandate


def can_add(
    *,
    mandate: TrendMandate,
    stage: str,
    cluster_upnl: float,
    protections_ok: bool,
    remaining_budget: float,
    resonance_ok: bool,
    volume_ok: bool,
    btc_giveback: bool,
    already_did_stage: bool,
    account_unknown: bool,
    account_effective_leverage: float = 0.0,
    account_effective_leverage_cap: float = 0.0,
) -> tuple[bool, str]:
    if already_did_stage:
        return False, "stage_already_done"
    if not allowed_stage(mandate.trend_level, stage):
        return False, "stage_not_for_level"
    if cluster_upnl < 0:
        return False, "no_add_on_loss"
    if not protections_ok:
        return False, "protection_missing"
    if remaining_budget <= 0:
        return False, "budget_exhausted"
    if account_unknown:
        return False, "account_unknown"
    if btc_giveback:
        return False, "btc_giveback"
    if not resonance_ok:
        return False, "resonance_down"
    if not volume_ok:
        return False, "volume_down"
    if stage == STAGE_FOLLOW and mandate.trend_level == "LOW":
        return False, "low_no_add"
    cap = float(account_effective_leverage_cap or 0.0)
    if cap > 0 and float(account_effective_leverage or 0.0) - 1e-9 > cap:
        return False, "ACCOUNT_EFFECTIVE_LEVERAGE_CAP"
    return True, "OK"


def hold_action(level: str, *, decaying: bool, invalid: bool, reverse: bool) -> str:
    if reverse or invalid:
        return "EXIT_ALL"
    if decaying and str(level).upper() == "HIGH":
        return "LOCK_PROFIT"
    if decaying:
        return "STOP_ADD"
    return "HOLD"


def downgrade_exit_count(from_level: str, to_level: str, n_open: int) -> int:
    """How many lowest-score names to drop on a level cut."""
    fr, to = str(from_level).upper(), str(to_level).upper()
    if fr == to:
        return 0
    if fr == "HIGH" and to == "MEDIUM":
        return max(0, n_open - 3)
    if to == "LOW":
        return max(0, n_open - 2)
    return 0


def omega_scales_first_leg(omega: float) -> float:
    """Ω cannot veto trend; it only shrinks the first clip."""
    try:
        om = float(omega)
    except (TypeError, ValueError):
        return 1.0
    if om >= 50:
        return 0.50
    if om >= 25:
        return 0.70
    return 1.0
