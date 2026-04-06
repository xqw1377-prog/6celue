"""
Strategy 4: Omega Factor Weighting

Multi-factor signal scoring using Spearman correlations and stability metrics.
Weights different factors (volume, trend, funding, OI, etc.) to produce
a composite confidence score that modulates position sizing.

Config reference: config/strategies/omega_v1_weights.yaml
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.logic_alignment import SignalResult
from core.physics_engine import PhysicsSnapshot
from core.truth import OMEGA_VACUUM_THRESHOLD
from strategies.base import BaseStrategy, StrategyVerdict, Verdict


@dataclass
class FactorWeights:
    """Spearman correlation-based factor weights."""
    vol_3m: float = 0.7347          # 3-minute volume correlation
    trend_8h: float = 0.0032        # 8-hour trend correlation
    event_impact: float = 0.0070    # Event impact correlation
    funding_rate: float = 0.0008    # Funding rate correlation
    ls_ratio: float = -0.0262       # Long/short ratio (negative = contrarian)
    oi_change: float = 0.0088       # Open interest change correlation

    # Stability metrics
    stability_score: float = 0.94
    monotonicity: bool = True

    # Thresholds
    lift_min: float = 1.5


DEFAULT_WEIGHTS = FactorWeights()


class OmegaWeightsStrategy(BaseStrategy):
    """
    Omega factor weighting strategy.

    Computes a composite score from multiple market factors weighted by
    their Spearman correlations with future PnL. Enhances signals when
    factors align, rejects when composite score is below threshold.
    """

    def __init__(self, weights: FactorWeights | None = None) -> None:
        self._weights = weights or DEFAULT_WEIGHTS

    @property
    def name(self) -> str:
        return "omega_weights"

    def evaluate(
        self,
        signal: SignalResult,
        snapshot: PhysicsSnapshot,
        symbol: str,
        context: dict[str, Any] | None = None,
    ) -> StrategyVerdict:
        ctx = context or {}

        # Extract available factor values from context
        factors = self._extract_factors(snapshot, ctx)
        composite_score = self._compute_composite_score(factors)
        w = self._weights

        # Score normalization: composite ranges roughly [-1, 1]
        # lift_min = 1.5 means we want composite * omega_normalized > 1.5
        omega_normalized = snapshot.omega / OMEGA_VACUUM_THRESHOLD if OMEGA_VACUUM_THRESHOLD > 0 else 0.0
        lift = composite_score * omega_normalized

        if lift < 0:
            return StrategyVerdict(
                strategy_name=self.name,
                verdict=Verdict.REJECT,
                reason=f"Negative composite score: {composite_score:.4f}, lift={lift:.4f}",
                adjustments={"composite_score": composite_score, "lift": lift},
            )

        if lift < w.lift_min:
            # Low confidence: reduce position
            multiplier = max(0.3, lift / w.lift_min)
            return StrategyVerdict(
                strategy_name=self.name,
                verdict=Verdict.PASS,
                reason=f"Low-confidence pass: lift={lift:.4f} < {w.lift_min}, position reduced",
                position_multiplier=multiplier,
                adjustments={"composite_score": composite_score, "lift": lift},
            )

        # High confidence: boost position
        multiplier = min(1.5, lift / w.lift_min)
        return StrategyVerdict(
            strategy_name=self.name,
            verdict=Verdict.ENHANCE,
            reason=f"High-confidence: lift={lift:.4f}, position boosted",
            position_multiplier=multiplier,
            adjustments={"composite_score": composite_score, "lift": lift},
        )

    def _extract_factors(
        self, snapshot: PhysicsSnapshot, ctx: dict[str, Any]
    ) -> dict[str, float]:
        """Extract factor values from physics snapshot and context."""
        return {
            "vol_3m": snapshot.volume / snapshot.vol_mean_24h if snapshot.vol_mean_24h > 0 else 1.0,
            "trend_8h": ctx.get("trend_score_8h", 0.0),
            "event_impact": 1.0 if snapshot.entity > snapshot.entity_avg_24h * 2 else 0.0,
            "funding_rate": ctx.get("funding_rate", 0.0),
            "ls_ratio": ctx.get("ls_ratio", 1.0),
            "oi_change": ctx.get("oi_change_pct", 0.0),
        }

    def _compute_composite_score(self, factors: dict[str, float]) -> float:
        """Weighted sum of normalized factors using Spearman correlations."""
        w = self._weights
        weights_map = {
            "vol_3m": w.vol_3m,
            "trend_8h": w.trend_8h,
            "event_impact": w.event_impact,
            "funding_rate": w.funding_rate,
            "ls_ratio": w.ls_ratio,
            "oi_change": w.oi_change,
        }

        total_weight = sum(abs(v) for v in weights_map.values())
        if total_weight == 0:
            return 0.0

        score = 0.0
        for factor_name, weight in weights_map.items():
            val = factors.get(factor_name, 0.0)
            score += weight * val

        return score / total_weight
