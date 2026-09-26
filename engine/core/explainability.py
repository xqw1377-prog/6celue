"""Execution Explainability Layer - Generate trade explanations.

Every trade produces a structured explanation answering:
- WHY ENTRY?
- WHY NOT EXIT EARLIER?
- WHY DESE DID/NOT TRIGGER?
- WHY TRAILING TOOK OVER?
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


class TradeExplanation:
    """Structured explanation for a single trade."""

    def __init__(
        self,
        symbol: str = "",
        side: str = "",
        entry_price: float = 0.0,
        exit_price: float = 0.0,
        pnl_r: float = 0.0,
        entry_reason: str = "",
        exit_reason: str = "",
        state_history: list[dict[str, Any]] | None = None,
        dese_status: str = "",
        dese_trigger: bool = False,
        dese_norm_dev: float = 0.0,
        dese_threshold: float = 0.0,
        trailing_status: str = "",
        trailing_armed_at_r: float = 0.0,
        trailing_triggered: bool = False,
        regime: str = "",
        cluster: str = "",
        strategy_version: str = "",
        hold_bars: int = 0,
    ):
        self.symbol = symbol
        self.side = side
        self.entry_price = entry_price
        self.exit_price = exit_price
        self.pnl_r = pnl_r
        self.entry_reason = entry_reason
        self.exit_reason = exit_reason
        self.state_history = state_history or []
        self.dese_status = dese_status
        self.dese_trigger = dese_trigger
        self.dese_norm_dev = dese_norm_dev
        self.dese_threshold = dese_threshold
        self.trailing_status = trailing_status
        self.trailing_armed_at_r = trailing_armed_at_r
        self.trailing_triggered = trailing_triggered
        self.regime = regime
        self.cluster = cluster
        self.strategy_version = strategy_version
        self.hold_bars = hold_bars

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "side": self.side,
            "entry_price": self.entry_price,
            "exit_price": self.exit_price,
            "pnl_r": round(self.pnl_r, 4),
            "entry_reason": self.entry_reason,
            "exit_reason": self.exit_reason,
            "state_history": self.state_history,
            "dese": {
                "status": self.dese_status,
                "triggered": self.dese_trigger,
                "norm_dev": round(self.dese_norm_dev, 4),
                "threshold": round(self.dese_threshold, 4),
            },
            "trailing": {
                "status": self.trailing_status,
                "armed_at_r": round(self.trailing_armed_at_r, 4),
                "triggered": self.trailing_triggered,
            },
            "regime": self.regime,
            "cluster": self.cluster,
            "strategy_version": self.strategy_version,
            "hold_bars": self.hold_bars,
        }

    def to_text(self) -> str:
        """Human-readable explanation."""
        lines = []
        lines.append(f"Trade: {self.symbol} {self.side} | PnL: {self.pnl_r:+.4f}R | Hold: {self.hold_bars} bars")
        lines.append(f"  Entry: {self.entry_reason}")
        lines.append(f"  Exit:  {self.exit_reason}")

        if self.dese_trigger:
            lines.append(f"  DESE:  TRIGGERED (norm_dev={self.dese_norm_dev:.4f} >= threshold={self.dese_threshold:.4f})")
        else:
            reason = self.dese_status or "not triggered"
            lines.append(f"  DESE:  {reason}")

        if self.trailing_triggered:
            lines.append(f"  Trail: TRIGGERED (armed at {self.trailing_armed_at_r:.2f}R)")
        else:
            lines.append(f"  Trail: {self.trailing_status or 'not triggered'}")

        if self.state_history:
            states = " → ".join(s.get("state", "?") for s in self.state_history)
            lines.append(f"  States: {states}")

        return "\n".join(lines)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False)


def generate_explanation(
    symbol: str,
    side: str,
    entry_price: float,
    exit_price: float,
    pnl_r: float,
    hold_bars: int,
    exit_reason: str,
    state_at_exit: str,
    dese_triggered: bool,
    dese_norm_dev: float,
    dese_threshold: float,
    trailing_triggered: bool,
    trailing_armed_at_r: float,
    best_r: float,
    cluster: str = "",
    strategy_version: str = "",
) -> TradeExplanation:
    """Generate a trade explanation from trade data."""

    # Entry reason
    entry_reason = f"signal_generated + state=EARLY + cluster={cluster}"

    # Exit reason
    if "ATR_STOP" in exit_reason:
        exit_text = f"ATR hard stop hit ({exit_reason})"
    elif "MARGIN_CAP" in exit_reason:
        exit_text = f"Margin cap breached ({exit_reason})"
    elif "DESE" in exit_reason:
        exit_text = f"DESE path deviation ({exit_reason})"
    elif "TRAILING" in exit_reason:
        exit_text = f"Trailing stop hit at {best_r:.2f}R ({exit_reason})"
    elif "MAX_RR" in exit_reason:
        exit_text = f"Max R:R reached ({exit_reason})"
    elif "TIMEOUT" in exit_reason:
        exit_text = f"Max hold bars exceeded ({exit_reason})"
    else:
        exit_text = exit_reason or "unknown"

    # DESE status
    if dese_triggered:
        dese_status = f"triggered (norm_dev={dese_norm_dev:.4f} >= {dese_threshold:.4f})"
    elif state_at_exit == "PROTECTED":
        dese_status = "disabled (state=PROTECTED)"
    elif trailing_triggered:
        dese_status = "inactive (trailing already active)"
    else:
        dese_status = "not triggered (deviation below threshold)"

    # Trailing status
    if trailing_triggered:
        trailing_status = f"triggered at {best_r:.2f}R"
    elif state_at_exit == "EARLY":
        trailing_status = "disabled (state=EARLY)"
    else:
        trailing_status = "armed but not triggered"

    return TradeExplanation(
        symbol=symbol,
        side=side,
        entry_price=entry_price,
        exit_price=exit_price,
        pnl_r=pnl_r,
        entry_reason=entry_reason,
        exit_reason=exit_text,
        dese_status=dese_status,
        dese_trigger=dese_triggered,
        dese_norm_dev=dese_norm_dev,
        dese_threshold=dese_threshold,
        trailing_status=trailing_status,
        trailing_armed_at_r=trailing_armed_at_r,
        trailing_triggered=trailing_triggered,
        cluster=cluster,
        strategy_version=strategy_version,
        hold_bars=hold_bars,
    )


def save_explanations(explanations: list[TradeExplanation], path: Path) -> None:
    """Save trade explanations to JSONL."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for exp in explanations:
            f.write(json.dumps(exp.to_dict(), ensure_ascii=False) + "\n")
