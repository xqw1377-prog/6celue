"""SPES v3.1 — Market Adaptive Decision Layer.

Fixes v3 over-pruning by:
1. Converting DISABLE → SOFT mode (OBSERVE/REDUCED/ACTIVE)
2. Unified scoring instead of multiple gate filters
3. Regime-aware thresholds (DRIFT lowers entry bar)

Core principle: Rank by probability of alpha, don't binary filter.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any


def _safe(v: float, default: float = 0.0) -> float:
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return default
    return float(v)


# ── Regime Multipliers ────────────────────────────────────────────
# DRIFT market = lower threshold (allow more trades)
# EXPANSION = higher threshold (be selective)
REGIME_MULTIPLIERS = {
    "DRIFT": 0.6,
    "REVERSION": 0.7,
    "MOMENTUM": 1.0,
    "DECELERATION": 1.0,
    "EXPANSION": 1.3,
    "COLLAPSE": 1.5,
    "UNKNOWN": 1.0,
}


@dataclass
class SymbolScore:
    symbol: str
    # Components
    alpha_score: float = 0.0      # from alpha_density
    regime_score: float = 0.0     # from R/V/A field
    stability_score: float = 0.0  # from survival
    risk_penalty: float = 0.0     # from drawdown/loss_rate
    # Final
    unified_score: float = 0.0
    # State
    mode: str = "ACTIVE"          # ACTIVE / REDUCED / OBSERVE
    leverage_mult: float = 1.0
    trading_enabled: bool = True
    reason_codes: list = None

    def __post_init__(self):
        if self.reason_codes is None:
            self.reason_codes = []


def compute_unified_score(
    *,
    alpha_density: float = 0.0,
    regime_score: float = 0.0,
    stability: float = 0.0,
    loss_rate: float = 0.0,
    drawdown_penalty: float = 0.0,
    w_alpha: float = 0.35,
    w_regime: float = 0.25,
    w_stability: float = 0.20,
    w_risk: float = 0.20,
) -> float:
    """Compute unified decision score ∈ [-1, +1].

    Higher = better opportunity. Not a filter, a ranking.
    """
    # Normalize components to [-1, +1]
    alpha_n = max(-1.0, min(1.0, _safe(alpha_density) * 10.0))  # scale density
    regime_n = max(-1.0, min(1.0, _safe(regime_score)))
    stability_n = max(-1.0, min(1.0, (_safe(stability) - 0.5) * 2.0))  # 0.5→0, 1.0→1
    risk_n = max(-1.0, min(1.0, _safe(loss_rate) + _safe(drawdown_penalty)))

    raw = (
        w_alpha * alpha_n
        + w_regime * regime_n
        + w_stability * stability_n
        - w_risk * risk_n
    )
    return max(-1.0, min(1.0, raw))


def decide_symbol_mode(
    survival_score: float,
    alpha_density: float,
    expectancy: float,
    loss_rate: float,
    trade_count: int,
    min_trades: int = 3,
) -> tuple[str, float, list[str]]:
    """Decide symbol mode: ACTIVE / REDUCED / OBSERVE.

    Returns (mode, leverage_mult, reason_codes).
    """
    reasons = []
    ss = _safe(survival_score)
    ad = _safe(alpha_density)
    exp = _safe(expectancy)
    lr = _safe(loss_rate)
    tc = _safe(trade_count, 0)

    # Very low sample → OBSERVE (not DISABLE)
    if tc < min_trades:
        if exp < 0:
            return "OBSERVE", 0.0, ["LOW_SAMPLE_NEGATIVE_EXPECTANCY"]
        else:
            return "REDUCED", 0.3, ["LOW_SAMPLE"]

    # Strong negative → OBSERVE
    if ad < -0.05 and exp < -0.1:
        return "OBSERVE", 0.0, ["STRONG_NEGATIVE_ALPHA"]

    # Moderate negative → REDUCED
    if exp < 0 or lr > 0.7:
        reasons.append("NEGATIVE_EXPECTANCY" if exp < 0 else "HIGH_LOSS_RATE")
        return "REDUCED", 0.3, reasons

    # Positive but weak → REDUCED
    if exp < 0.1 or lr > 0.5:
        reasons.append("WEAK_ALPHA" if exp < 0.1 else "MODERATE_LOSS_RATE")
        return "REDUCED", 0.5, reasons

    # Strong positive → ACTIVE
    return "ACTIVE", 1.0, ["POSITIVE_ALPHA"]


def get_regime_multiplier(regime_state: str) -> float:
    """Get threshold multiplier for current regime.

    DRIFT = 0.6 (lower bar, allow more trades)
    EXPANSION = 1.3 (higher bar, be selective)
    """
    return REGIME_MULTIPLIERS.get(str(regime_state or "UNKNOWN").upper(), 1.0)


def build_spes_v31_policy(
    symbol_metrics: dict[str, dict[str, Any]],
    regime_states: dict[str, str] | None = None,
    *,
    min_trades: int = 3,
) -> dict[str, Any]:
    """Build SPES v3.1 policy with soft pruning and regime awareness.

    Args:
        symbol_metrics: {symbol: {metrics: {alpha_density, expectancy, loss_rate, survival_score, ...}}}
        regime_states: {symbol: regime_state} from field engine
    """
    regime_states = regime_states or {}
    symbols = {}

    for sym, data in sorted(symbol_metrics.items()):
        # Metrics may be nested under 'metrics' key
        metrics = data.get("metrics", data)
        ss = _safe(metrics.get("survival_score", data.get("survival_score")))
        ad = _safe(metrics.get("alpha_density_r_per_hour", data.get("alpha_density_r_per_hour")))
        exp = _safe(metrics.get("expectancy_r", data.get("expectancy_r")))
        lr = _safe(metrics.get("loss_rate", data.get("loss_rate")))
        tc = int(_safe(metrics.get("trade_count", data.get("trade_count")), 0))

        mode, lev_mult, reasons = decide_symbol_mode(
            survival_score=ss,
            alpha_density=ad,
            expectancy=exp,
            loss_rate=lr,
            trade_count=tc,
            min_trades=min_trades,
        )

        # Regime adjustment
        regime = regime_states.get(sym, "UNKNOWN")
        regime_mult = get_regime_multiplier(regime)

        # Unified score
        score = compute_unified_score(
            alpha_density=ad,
            regime_score=0.0,  # will be filled by field engine
            stability=ss,
            loss_rate=lr,
        )

        # Adjust leverage by regime
        adjusted_lev = lev_mult
        if mode == "REDUCED" and regime in ("DRIFT", "REVERSION"):
            # In DRIFT, allow slightly more leverage for REDUCED symbols
            adjusted_lev = min(0.5, lev_mult * 1.2)

        symbols[sym] = {
            "symbol": sym,
            "mode": mode,
            "trading_enabled": mode != "OBSERVE",
            "leverage_mult": adjusted_lev,
            "max_notional_mult": adjusted_lev,
            "unified_score": round(score, 4),
            "regime": regime,
            "regime_multiplier": regime_mult,
            "reason_codes": reasons,
            "metrics": {
                "survival_score": round(ss, 4),
                "alpha_density_r_per_hour": round(ad, 6),
                "expectancy_r": round(exp, 6),
                "loss_rate": round(lr, 4),
                "trade_count": tc,
            },
        }

    active = [s for s, d in symbols.items() if d["mode"] == "ACTIVE"]
    reduced = [s for s, d in symbols.items() if d["mode"] == "REDUCED"]
    observe = [s for s, d in symbols.items() if d["mode"] == "OBSERVE"]

    return {
        "version": "spes_v3.1",
        "summary": {
            "symbol_count": len(symbols),
            "active_count": len(active),
            "reduced_count": len(reduced),
            "observe_count": len(observe),
        },
        "modes": {
            "ACTIVE": sorted(active),
            "REDUCED": sorted(reduced),
            "OBSERVE": sorted(observe),
        },
        "symbols": symbols,
    }
