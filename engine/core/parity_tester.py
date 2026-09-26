"""Execution Parity Tester - Verify backtest == live decisions.

Records decision snapshots during both backtest and live execution,
then compares them to ensure strict parity.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


class DecisionSnapshot:
    """Single decision point in a trade's lifecycle."""

    def __init__(
        self,
        symbol: str = "",
        bar_ts_ms: int = 0,
        state: str = "",
        dese_norm_dev: float = 0.0,
        dese_threshold: float = 0.0,
        dese_triggered: bool = False,
        trailing_active: bool = False,
        trailing_intensity: str = "",
        best_r: float = 0.0,
        atr_stop_price: float = 0.0,
        margin_cap_price: float = 0.0,
        final_exit: str = "",
        exit_reason: str = "",
    ):
        self.symbol = symbol
        self.bar_ts_ms = bar_ts_ms
        self.state = state
        self.dese_norm_dev = dese_norm_dev
        self.dese_threshold = dese_threshold
        self.dese_triggered = dese_triggered
        self.trailing_active = trailing_active
        self.trailing_intensity = trailing_intensity
        self.best_r = best_r
        self.atr_stop_price = atr_stop_price
        self.margin_cap_price = margin_cap_price
        self.final_exit = final_exit
        self.exit_reason = exit_reason

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "bar_ts_ms": self.bar_ts_ms,
            "state": self.state,
            "dese_norm_dev": round(self.dese_norm_dev, 6),
            "dese_threshold": round(self.dese_threshold, 6),
            "dese_triggered": self.dese_triggered,
            "trailing_active": self.trailing_active,
            "trailing_intensity": self.trailing_intensity,
            "best_r": round(self.best_r, 4),
            "atr_stop_price": round(self.atr_stop_price, 8),
            "margin_cap_price": round(self.margin_cap_price, 8),
            "final_exit": self.final_exit,
            "exit_reason": self.exit_reason,
        }

    def matches(self, other: "DecisionSnapshot") -> bool:
        """Check if two snapshots make the same decision."""
        if self.final_exit != other.final_exit:
            return False
        if self.state != other.state:
            return False
        if self.dese_triggered != other.dese_triggered:
            return False
        return True


class ParityReport:
    """Result of comparing backtest vs live decisions."""

    def __init__(self, symbol: str):
        self.symbol = symbol
        self.total_decisions = 0
        self.matching = 0
        self.mismatches: list[dict[str, Any]] = []

    @property
    def parity_score(self) -> float:
        if self.total_decisions == 0:
            return 1.0
        return self.matching / self.total_decisions

    def add_comparison(self, backtest: DecisionSnapshot, live: DecisionSnapshot):
        self.total_decisions += 1
        if backtest.matches(live):
            self.matching += 1
        else:
            self.mismatches.append({
                "bar_ts_ms": backtest.bar_ts_ms,
                "bt_exit": backtest.final_exit,
                "live_exit": live.final_exit,
                "bt_state": backtest.state,
                "live_state": live.state,
                "bt_dese": backtest.dese_triggered,
                "live_dese": live.dese_triggered,
            })

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "total_decisions": self.total_decisions,
            "matching": self.matching,
            "mismatch_count": len(self.mismatches),
            "parity_score": round(self.parity_score * 100, 2),
            "mismatches": self.mismatches[:10],
        }


def compare_snapshots(
    bt_snapshots: list[DecisionSnapshot],
    live_snapshots: list[DecisionSnapshot],
    symbol: str = "",
) -> ParityReport:
    """Compare backtest decision snapshots against live snapshots.

    Matches by bar_ts_ms (timestamp alignment).
    """
    report = ParityReport(symbol)

    live_by_ts = {s.bar_ts_ms: s for s in live_snapshots}

    for bt in bt_snapshots:
        live = live_by_ts.get(bt.bar_ts_ms)
        if live is None:
            report.total_decisions += 1
            report.mismatches.append({
                "bar_ts_ms": bt.bar_ts_ms,
                "bt_exit": bt.final_exit,
                "live_exit": "MISSING",
                "bt_state": bt.state,
                "live_state": "N/A",
                "bt_dese": bt.dese_triggered,
                "live_dese": False,
            })
            continue
        report.add_comparison(bt, live)

    return report


def load_snapshots_from_jsonl(path: Path) -> list[DecisionSnapshot]:
    """Load decision snapshots from a JSONL file."""
    snapshots = []
    if not path.exists():
        return snapshots
    for line in path.read_text(encoding="utf-8").strip().split("\n"):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
            snapshots.append(DecisionSnapshot(**d))
        except Exception:
            continue
    return snapshots


def save_snapshots(snapshots: list[DecisionSnapshot], path: Path) -> None:
    """Save decision snapshots to JSONL."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for s in snapshots:
            f.write(json.dumps(s.to_dict(), ensure_ascii=False) + "\n")
