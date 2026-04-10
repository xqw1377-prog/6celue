"""
Daily Review Module: generates end-of-day performance reports and
suggests parameter adjustments based on historical data analysis.

Key principle: suggestions are NEVER auto-applied. They require
manual confirmation via the dashboard before taking effect.

The review engine:
1. Aggregates per-coin statistics from trade/signal history
2. Analyzes factor effectiveness (Omega hit-rate, signal quality)
3. Computes optimal parameter suggestions via simple grid search
4. Writes suggestions to DashboardState for human review
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any

from core.truth import (
    EDGE_THRESHOLD,
    OMEGA_VACUUM_THRESHOLD,
    VOLUME_SHRINK_RATIO,
)
from dashboard.state import (
    CoinReviewStats,
    DailyReview,
    DashboardState,
    FactorSuggestion,
    SignalRecord,
    TradeRecord,
)

logger = logging.getLogger(__name__)

# Symbols
DEFAULT_SYMBOLS = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
    "DOGEUSDT", "ADAUSDT", "DOTUSDT", "LINKUSDT", "LTCUSDT",
    "TAOUSDT", "AAVEUSDT",
]


class DailyReviewEngine:
    """
    Generates daily review reports and parameter optimization suggestions.

    Usage:
        engine = DailyReviewEngine()
        review = engine.generate_review(state, date="2026-04-06")
        # review.suggestions contains proposed changes
        # User reviews in dashboard and clicks "confirm" to apply
    """

    def __init__(self, symbols: list[str] | None = None) -> None:
        self._symbols = symbols or DEFAULT_SYMBOLS

    def generate_review(
        self,
        state: DashboardState,
        date: str | None = None,
    ) -> DailyReview:
        """
        Generate a daily review report.

        Args:
            state: Current dashboard state with trades/signals history
            date: Review date (YYYY-MM-DD), defaults to today UTC
        """
        if date is None:
            date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        logger.info("[DailyReview] Generating review for %s", date)

        # Filter trades and signals for the review date
        day_trades = self._filter_by_date(state.trades, date)
        day_signals = self._filter_signals_by_date(state.signals, date)

        # Per-coin stats
        coin_stats: list[CoinReviewStats] = []
        for sym in self._symbols:
            stats = self._compute_coin_stats(sym, day_trades, day_signals)
            coin_stats.append(stats)

        # Overall stats
        total_trades = sum(cs.trade_count for cs in coin_stats)
        total_pnl = sum(cs.total_pnl for cs in coin_stats)
        total_wins = sum(cs.win_count for cs in coin_stats)
        overall_wr = (total_wins / total_trades) if total_trades > 0 else 0.0

        # Generate suggestions
        suggestions = self._generate_suggestions(
            coin_stats, day_trades, day_signals, state
        )

        review = DailyReview(
            review_date=date,
            generated_at=time.time(),
            coin_stats=coin_stats,
            total_pnl=total_pnl,
            total_trades=total_trades,
            overall_win_rate=overall_wr,
            suggestions=suggestions,
            applied=False,
        )

        logger.info(
            "[DailyReview] Report: date=%s trades=%d pnl=$%.2f wr=%.1f%% suggestions=%d",
            date, total_trades, total_pnl, overall_wr * 100, len(suggestions),
        )

        return review

    def _filter_by_date(
        self, trades: list[TradeRecord], date: str
    ) -> list[TradeRecord]:
        """Filter trades closed on the given date."""
        result = []
        for t in trades:
            if t.closed_at > 0:
                trade_date = datetime.fromtimestamp(
                    t.closed_at, tz=timezone.utc
                ).strftime("%Y-%m-%d")
                if trade_date == date:
                    result.append(t)
        return result

    def _filter_signals_by_date(
        self, signals: list[SignalRecord], date: str
    ) -> list[SignalRecord]:
        """Filter signals generated on the given date."""
        result = []
        for s in signals:
            if s.timestamp > 0:
                sig_date = datetime.fromtimestamp(
                    s.timestamp, tz=timezone.utc
                ).strftime("%Y-%m-%d")
                if sig_date == date:
                    result.append(s)
        return result

    def _compute_coin_stats(
        self,
        symbol: str,
        trades: list[TradeRecord],
        signals: list[SignalRecord],
    ) -> CoinReviewStats:
        """Compute review statistics for a single coin."""
        sym_trades = [t for t in trades if t.symbol == symbol]
        sym_signals = [s for s in signals if s.symbol == symbol]

        wins = [t for t in sym_trades if t.outcome == "tp"]
        losses = [t for t in sym_trades if t.outcome == "sl"]

        win_pnls = [t.pnl_usd for t in wins]
        loss_pnls = [abs(t.pnl_usd) for t in losses]

        avg_win = (sum(win_pnls) / len(win_pnls)) if win_pnls else 0.0
        avg_loss = (sum(loss_pnls) / len(loss_pnls)) if loss_pnls else 0.0
        total_win_pnl = sum(win_pnls)
        total_loss_pnl = sum(loss_pnls)
        profit_factor = (total_win_pnl / total_loss_pnl) if total_loss_pnl > 0 else float("inf") if total_win_pnl > 0 else 0.0

        executed_signals = [s for s in sym_signals if s.action == "executed"]
        signal_hit_rate = (
            len(executed_signals) / len(sym_signals)
        ) if sym_signals else 0.0

        omega_entries = [t.omega_at_entry for t in sym_trades if t.omega_at_entry > 0]
        avg_omega = (sum(omega_entries) / len(omega_entries)) if omega_entries else 0.0

        all_pnls = [t.pnl_usd for t in sym_trades]
        best_pnl = max(all_pnls) if all_pnls else 0.0
        worst_pnl = min(all_pnls) if all_pnls else 0.0

        hold_times = []
        for t in sym_trades:
            if t.opened_at > 0 and t.closed_at > t.opened_at:
                hold_times.append((t.closed_at - t.opened_at) / 60.0)
        avg_hold = (sum(hold_times) / len(hold_times)) if hold_times else 0.0

        tc = len(sym_trades)
        wr = (len(wins) / tc) if tc > 0 else 0.0

        return CoinReviewStats(
            symbol=symbol,
            trade_count=tc,
            win_count=len(wins),
            loss_count=len(losses),
            win_rate=wr,
            total_pnl=sum(t.pnl_usd for t in sym_trades),
            avg_win=avg_win,
            avg_loss=avg_loss,
            profit_factor=profit_factor,
            signal_count=len(sym_signals),
            signal_hit_rate=signal_hit_rate,
            avg_omega_at_entry=avg_omega,
            best_trade_pnl=best_pnl,
            worst_trade_pnl=worst_pnl,
            avg_hold_time_min=avg_hold,
        )

    def _generate_suggestions(
        self,
        coin_stats: list[CoinReviewStats],
        trades: list[TradeRecord],
        signals: list[SignalRecord],
        state: DashboardState,
    ) -> list[FactorSuggestion]:
        """
        Analyze performance and generate parameter adjustment suggestions.

        Each suggestion includes reason, expected impact, and confidence.
        Suggestions are NOT auto-applied - they need human confirmation.
        """
        suggestions: list[FactorSuggestion] = []

        # 1. Omega threshold analysis
        omega_suggestion = self._analyze_omega_threshold(trades, signals)
        if omega_suggestion:
            suggestions.append(omega_suggestion)

        # 2. Volume shrink ratio analysis
        vol_suggestion = self._analyze_volume_ratio(trades, signals)
        if vol_suggestion:
            suggestions.append(vol_suggestion)

        # 3. Edge threshold analysis
        edge_suggestion = self._analyze_edge_threshold(trades)
        if edge_suggestion:
            suggestions.append(edge_suggestion)

        # 4. Per-coin specific suggestions
        for cs in coin_stats:
            coin_suggestions = self._analyze_coin_performance(cs)
            suggestions.extend(coin_suggestions)

        return suggestions

    def _analyze_omega_threshold(
        self,
        trades: list[TradeRecord],
        signals: list[SignalRecord],
    ) -> FactorSuggestion | None:
        """Analyze if Omega threshold should be adjusted."""
        if len(trades) < 5:
            return None

        # Group trades by omega range
        low_omega = [t for t in trades if 0 < t.omega_at_entry < OMEGA_VACUUM_THRESHOLD]
        high_omega = [t for t in trades if t.omega_at_entry >= OMEGA_VACUUM_THRESHOLD]

        if not high_omega:
            return None

        high_wr = sum(1 for t in high_omega if t.outcome == "tp") / len(high_omega)
        high_avg_pnl = sum(t.pnl_usd for t in high_omega) / len(high_omega)

        # If high-omega trades have poor win-rate, suggest raising threshold
        if high_wr < 0.45 and len(high_omega) >= 3:
            # Find the omega value that would improve win-rate
            sorted_trades = sorted(high_omega, key=lambda t: t.omega_at_entry)
            # Try raising threshold by 0.2
            new_threshold = OMEGA_VACUUM_THRESHOLD + 0.2
            filtered = [t for t in sorted_trades if t.omega_at_entry >= new_threshold]
            if filtered:
                new_wr = sum(1 for t in filtered if t.outcome == "tp") / len(filtered)
                if new_wr > high_wr + 0.05:
                    return FactorSuggestion(
                        factor_name="omega_vacuum_threshold",
                        current_value=OMEGA_VACUUM_THRESHOLD,
                        suggested_value=new_threshold,
                        reason=f"高Omega交易胜率偏低({high_wr:.0%})，提高阈值可过滤弱信号",
                        impact_estimate=f"预计胜率提升至 {new_wr:.0%}，但信号数减少 {len(high_omega)-len(filtered)} 个",
                        confidence=min(0.8, len(high_omega) / 20),
                    )

        # If high-omega trades have great win-rate, suggest lowering threshold
        if high_wr > 0.7 and low_omega:
            low_wr = sum(1 for t in low_omega if t.outcome == "tp") / len(low_omega) if low_omega else 0
            if low_wr > 0.5:
                new_threshold = OMEGA_VACUUM_THRESHOLD - 0.2
                return FactorSuggestion(
                    factor_name="omega_vacuum_threshold",
                    current_value=OMEGA_VACUUM_THRESHOLD,
                    suggested_value=max(2.0, new_threshold),
                    reason=f"低Omega区间({new_threshold:.1f}-{OMEGA_VACUUM_THRESHOLD})也有 {low_wr:.0%} 胜率",
                    impact_estimate=f"可捕获更多交易机会，当前高Omega胜率 {high_wr:.0%}",
                    confidence=min(0.6, len(low_omega) / 15),
                )

        return None

    def _analyze_volume_ratio(
        self,
        trades: list[TradeRecord],
        signals: list[SignalRecord],
    ) -> FactorSuggestion | None:
        """Analyze if volume shrink ratio should be adjusted."""
        # Check signal rejection rate due to volume
        vol_rejects = [
            s for s in signals
            if "volume" in s.reject_reason.lower() or "shrink" in s.reject_reason.lower()
        ]
        total_signals = len(signals)
        if total_signals < 10:
            return None

        reject_ratio = len(vol_rejects) / total_signals
        if reject_ratio > 0.3:
            # Too many volume rejections - suggest relaxing
            new_ratio = min(0.6, VOLUME_SHRINK_RATIO + 0.1)
            return FactorSuggestion(
                factor_name="volume_shrink_ratio",
                current_value=VOLUME_SHRINK_RATIO,
                suggested_value=new_ratio,
                reason=f"成交量过滤拒绝了 {reject_ratio:.0%} 的信号，可能过于严格",
                impact_estimate=f"放宽至 {new_ratio:.1f} 可增加约 {len(vol_rejects)} 个信号机会",
                confidence=0.5,
            )

        return None

    def _analyze_edge_threshold(
        self,
        trades: list[TradeRecord],
    ) -> FactorSuggestion | None:
        """Analyze if edge threshold needs adjustment based on trade outcomes."""
        if len(trades) < 10:
            return None

        # Check if many trades are stopped out quickly (suggesting edge is too tight)
        quick_stops = [
            t for t in trades
            if t.outcome == "sl" and t.opened_at > 0 and t.closed_at > 0
            and (t.closed_at - t.opened_at) < 180  # Stopped out in < 3 min
        ]

        if len(quick_stops) > len(trades) * 0.3:
            new_edge = EDGE_THRESHOLD * 1.5
            return FactorSuggestion(
                factor_name="edge_threshold",
                current_value=EDGE_THRESHOLD,
                suggested_value=new_edge,
                reason=f"{len(quick_stops)}/{len(trades)} 笔交易在3分钟内止损，边缘阈值可能过窄",
                impact_estimate=f"提高至 {new_edge:.4f} 可减少假突破入场",
                confidence=min(0.7, len(quick_stops) / 10),
            )

        return None

    def _analyze_coin_performance(
        self,
        cs: CoinReviewStats,
    ) -> list[FactorSuggestion]:
        """Generate per-coin performance suggestions."""
        suggestions: list[FactorSuggestion] = []

        if cs.trade_count < 3:
            return suggestions

        # Coin with very low win-rate
        if cs.win_rate < 0.35 and cs.trade_count >= 5:
            suggestions.append(FactorSuggestion(
                factor_name=f"{cs.symbol}_risk_reduction",
                current_value=1.0,
                suggested_value=0.5,
                reason=f"{cs.symbol} 胜率仅 {cs.win_rate:.0%}（{cs.win_count}/{cs.trade_count}），建议降低仓位倍数",
                impact_estimate="降低该币种仓位至50%可减少亏损暴露",
                confidence=min(0.7, cs.trade_count / 15),
            ))

        # Coin with excellent performance - suggest increasing allocation
        if cs.win_rate > 0.7 and cs.profit_factor > 2.0 and cs.trade_count >= 5:
            suggestions.append(FactorSuggestion(
                factor_name=f"{cs.symbol}_weight_increase",
                current_value=1.0,
                suggested_value=1.3,
                reason=f"{cs.symbol} 表现优异：胜率 {cs.win_rate:.0%}，盈亏比 {cs.profit_factor:.1f}",
                impact_estimate="建议增加该币种资金权重至130%",
                confidence=min(0.6, cs.trade_count / 20),
            ))

        return suggestions

    def apply_suggestions(
        self,
        review: DailyReview,
        approved_indices: list[int],
    ) -> dict[str, float]:
        """
        Mark selected suggestions as applied and return the new values.

        This is called when the user confirms suggestions in the dashboard.
        Returns a dict of {factor_name: new_value} to be applied.

        Args:
            review: The review containing suggestions
            approved_indices: Indices of suggestions the user approved
        """
        applied: dict[str, float] = {}
        for idx in approved_indices:
            if 0 <= idx < len(review.suggestions):
                s = review.suggestions[idx]
                applied[s.factor_name] = s.suggested_value
                logger.info(
                    "[DailyReview] Applied: %s = %.4f (was %.4f) — %s",
                    s.factor_name, s.suggested_value, s.current_value, s.reason,
                )

        review.applied = True
        review.applied_at = time.time()
        review.applied_by = "manual"
        return applied
