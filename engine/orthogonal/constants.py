"""Orthogonal state enums and shared constants (P0 shadow).

Frozen by docs/ORTHOGONAL_STATE_BASELINE_20260822.md.
P1/P2 live-consumable when V5_ORTHOGONAL_ENFORCE=1; RegimeRouter still shadows.
"""
from __future__ import annotations

import os

RULE_VERSION = "ortho-accident-p0-20260823"
PORTFOLIO_RULE_VERSION = "portfolio-regime-20260823"

PR_TREND_UP = "TREND_UP"
PR_TREND_DOWN = "TREND_DOWN"
PR_MAJOR_TREND_UP = "MAJOR_TREND_UP"
PR_MAJOR_TREND_DOWN = "MAJOR_TREND_DOWN"
PR_RANGE = "RANGE"
PR_TRANSITION = "TRANSITION"
PR_UNKNOWN = "UNKNOWN"

# WEAK_BIAS_MR_HANDOVER_V1 — independent of portfolio_regime / engine.
BIAS_NONE = "NONE"
BIAS_WEAK_UP = "WEAK_UP"
BIAS_WEAK_DOWN = "WEAK_DOWN"
BIAS_CLEAR_UP = "CLEAR_UP"
BIAS_CLEAR_DOWN = "CLEAR_DOWN"
BIAS_STRONG_UP = "STRONG_UP"
BIAS_STRONG_DOWN = "STRONG_DOWN"
BIAS_UNKNOWN = "UNKNOWN"
BIAS_WEAK = frozenset({BIAS_WEAK_UP, BIAS_WEAK_DOWN})
BIAS_CLEAR = frozenset({BIAS_CLEAR_UP, BIAS_CLEAR_DOWN})
BIAS_STRONG = frozenset({BIAS_STRONG_UP, BIAS_STRONG_DOWN})
BIAS_TREND_GRADE = BIAS_CLEAR | BIAS_STRONG
PORTFOLIO_REGIMES = frozenset({
    PR_TREND_UP, PR_TREND_DOWN, PR_MAJOR_TREND_UP, PR_MAJOR_TREND_DOWN,
    PR_RANGE, PR_TRANSITION, PR_UNKNOWN,
})

COIN_UP = "UP"
COIN_DOWN = "DOWN"
COIN_NONE = "NONE"
COIN_UNKNOWN = "UNKNOWN"
COIN_STATES = frozenset({COIN_UP, COIN_DOWN, COIN_NONE, COIN_UNKNOWN})

BREADTH_RISK_ON = "RISK_ON"
BREADTH_MIXED = "MIXED"
BREADTH_RISK_OFF = "RISK_OFF"
BREADTH_UNKNOWN = "UNKNOWN"
BREADTH_STATES = frozenset({
    BREADTH_RISK_ON, BREADTH_MIXED, BREADTH_RISK_OFF, BREADTH_UNKNOWN,
})

SRC_SLOW = "SLOW"
SRC_FAST = "FAST"

PHASE_OBSERVING = "OBSERVING"
PHASE_FAST_TRANSITION = "FAST_TRANSITION"
PHASE_CONFIRMED = "CONFIRMED"
PHASE_REJECTED = "REJECTED"
PHASE_NORMAL = "NORMAL"
PHASE_SHOCK = "SHOCK"

SHOCK_NORMAL = "NORMAL"
SHOCK_UP = "UP_SHOCK"
SHOCK_DOWN = "DOWN_SHOCK"
SHOCK_UNKNOWN = "UNKNOWN"
SHOCK_STATES = frozenset({SHOCK_NORMAL, SHOCK_UP, SHOCK_DOWN, SHOCK_UNKNOWN})

DIR_HOLD = "HOLD"
DIR_PROTECT = "PROTECT"
DIR_REDUCE = "REDUCE"
DIR_EXIT = "EXIT"
DIRECTIVE_RANK = {DIR_HOLD: 0, DIR_PROTECT: 1, DIR_REDUCE: 2, DIR_EXIT: 3}

ENGINE_TREND = "TREND"
ENGINE_MR = "MR"
ENGINE_NONE = "NONE"

SIDE_LONG = "LONG"
SIDE_SHORT = "SHORT"
SIDE_NONE = "NONE"

ENTRY_NORMAL = "NORMAL_TREND"
ENTRY_FAST_PROBE = "FAST_PROBE"
ENTRY_MR_EDGE = "MR_EDGE"
ENTRY_BLOCKED = "BLOCKED"

GATE_PASS = "PASS"
GATE_BLOCK = "BLOCK"
GATE_PROBE_ONLY = "PROBE_ONLY"
GATE_UNKNOWN = "UNKNOWN"

BTC_Q_READY = "READY"
BTC_Q_STALE = "STALE"
BTC_Q_UNKNOWN = "UNKNOWN"

DIR_FLAT = "FLAT"
DIR_INSUFFICIENT = "INSUFFICIENT"

ORIGIN_LEGACY = "LEGACY_UNKNOWN"

REASON_BTC_DATA_UNKNOWN = "BTC_DATA_UNKNOWN"
REASON_CURRENT_DIRECTION_CONFLICT = "CURRENT_DIRECTION_CONFLICT"
REASON_BREADTH_DETERIORATING = "BREADTH_DETERIORATING"
REASON_POSITION_PROVENANCE_UNKNOWN = "POSITION_PROVENANCE_UNKNOWN"
REASON_INSUFFICIENT_COVERAGE = "INSUFFICIENT_COVERAGE"
REASON_BAR_GAP_IN_REQUIRED_WINDOW = "BAR_GAP_IN_REQUIRED_WINDOW"
REASON_BREADTH_COVERAGE_INSUFFICIENT = "BREADTH_COVERAGE_INSUFFICIENT"
REASON_STARTUP_WARMUP_INCOMPLETE = "STARTUP_WARMUP_INCOMPLETE"
COVERAGE_RULE_VERSION = "coverage-event-window-20260824"

BTC_VOTE_ALIASES = frozenset({"BTC", "BTCUSDT", "BTCUSD", "BTCUSDC"})

HARD_STRUCTURE_BREAK = "STRUCTURE_BREAK"
HARD_PROTECT_STOP = "PROTECT_STOP"
HARD_FAST_REVERSE = "FAST_REVERSE_CONFIRMED"


def env_truthy(name: str, default: str = "0") -> bool:
    return str(os.environ.get(name, default) or default).strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError):
        return float(default)


def env_int(name: str, default: int) -> int:
    try:
        return int(float(os.environ.get(name, str(default)) or default))
    except (TypeError, ValueError):
        return int(default)


def shadow_enabled() -> bool:
    return env_truthy("V5_ORTHOGONAL_SHADOW", "1")


def enforce_enabled() -> bool:
    """When 1, agent pre_open / trend open consume OrthogonalPermission."""
    return env_truthy("V5_ORTHOGONAL_ENFORCE", "0")


def p1_enabled() -> bool:
    """Full 24-coin breadth + BTCShock FAST machine + FAST_PROBE."""
    return env_truthy("V5_ORTHOGONAL_P1", "0")


def p2_enabled() -> bool:
    """Rolling BTC corr/beta + staged size."""
    return env_truthy("V5_ORTHOGONAL_P2", "0")


def portfolio_shadow_enabled() -> bool:
    return env_truthy("V5_PORTFOLIO_REGIME_SHADOW", "1")


def portfolio_enforce_enabled() -> bool:
    """When 1, portfolio_engine is global open gate (with orthogonal ENFORCE)."""
    return env_truthy("V5_PORTFOLIO_REGIME_ENFORCE", "0")


def portfolio_regime_active() -> bool:
    """Portfolio classifier participates (shadow and/or enforce)."""
    return portfolio_shadow_enabled() or portfolio_enforce_enabled()


# SHOCK cancel-intent reason codes (idempotent per shock id; never flatten/reverse).
CANCEL_UNFILLED_OPEN = "SHOCK_CANCEL_UNFILLED_OPEN"
CANCEL_PROTECT_NO_FLATTEN = "SHOCK_PROTECT_NO_FLATTEN"
CANCEL_NO_REVERSE = "SHOCK_NO_REVERSE"
CANCEL_NO_CHASE = "SHOCK_NO_CHASE"
CANCEL_DATA_ANOMALY = "SHOCK_DATA_ANOMALY_WICK"

CORR_HIGH = "HIGH"
CORR_MID = "MID"
CORR_LOW = "LOW"

STAGE_PROBE = "FAST_PROBE"
STAGE_M15 = "M15"
STAGE_H1 = "H1"
STAGE_FULL = "FULL"


def is_btc_symbol(symbol: str) -> bool:
    s = str(symbol or "").upper().replace("/", "").split(":")[0]
    return s in BTC_VOTE_ALIASES or s.startswith("BTCUSDT")


def btc_new_opens_allowed() -> bool:
    """Live default: BTC is observer-only. New opens require explicit opt-in."""
    return str(os.environ.get("V5_ALLOW_BTC_TRADING", "0") or "0").strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def btc_open_block_reason(symbol: str) -> str:
    """Reject reason for a BTC new-open, or empty if this symbol may open."""
    if not is_btc_symbol(symbol):
        return ""
    if btc_new_opens_allowed():
        return ""
    return "BTC_OBSERVER_ONLY"


def sanitize_coin_reason(reason: str) -> str:
    """Invariant: 3m ADX must never appear in CoinTrend change reasons."""
    parts = [p.strip() for p in str(reason or "").replace(",", ";").split(";") if p.strip()]
    kept = [p for p in parts if "adx" not in p.lower()]
    return ";".join(kept)
