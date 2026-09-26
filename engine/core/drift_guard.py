"""Parity Drift Guard - Detect execution vs backtest divergence.

Monitors live execution decisions against backtest expectations.
Alerts and freezes strategy when drift exceeds threshold.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]

DRIFT_THRESHOLD_PCT = 0.02  # 2% divergence triggers alert
DRIFT_FREEZE_THRESHOLD = 0.05  # 5% triggers strategy freeze


class DriftRecord:
    """Single drift measurement."""

    def __init__(
        self,
        symbol: str,
        bar_ts_ms: int,
        bt_exit: str,
        live_exit: str,
        bt_state: str,
        live_state: str,
        match: bool,
    ):
        self.symbol = symbol
        self.bar_ts_ms = bar_ts_ms
        self.bt_exit = bt_exit
        self.live_exit = live_exit
        self.bt_state = bt_state
        self.live_state = live_state
        self.match = match

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "bar_ts_ms": self.bar_ts_ms,
            "bt_exit": self.bt_exit,
            "live_exit": self.live_exit,
            "bt_state": self.bt_state,
            "live_state": self.live_state,
            "match": self.match,
        }


class DriftReport:
    """Aggregated drift report for a symbol."""

    def __init__(self, symbol: str):
        self.symbol = symbol
        self.total_checks = 0
        self.matches = 0
        self.drifts: list[DriftRecord] = []

    @property
    def drift_rate(self) -> float:
        if self.total_checks == 0:
            return 0.0
        return (self.total_checks - self.matches) / self.total_checks

    @property
    def is_alert(self) -> bool:
        return self.drift_rate >= DRIFT_THRESHOLD_PCT

    @property
    def is_freeze(self) -> bool:
        return self.drift_rate >= DRIFT_FREEZE_THRESHOLD

    def add(self, record: DriftRecord):
        self.total_checks += 1
        if record.match:
            self.matches += 1
        else:
            self.drifts.append(record)

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "total_checks": self.total_checks,
            "matches": self.matches,
            "drift_count": len(self.drifts),
            "drift_rate": round(self.drift_rate * 100, 2),
            "is_alert": self.is_alert,
            "is_freeze": self.is_freeze,
            "recent_drifts": [d.to_dict() for d in self.drifts[-5:]],
        }


class ParityDriftGuard:
    """Monitors parity between live execution and backtest decisions."""

    def __init__(self):
        self.reports: dict[str, DriftReport] = {}
        self.frozen_symbols: set[str] = set()

    def check(
        self,
        symbol: str,
        bar_ts_ms: int,
        bt_exit: str,
        live_exit: str,
        bt_state: str = "",
        live_state: str = "",
    ) -> DriftReport:
        """Record a parity check and return updated report."""
        if symbol not in self.reports:
            self.reports[symbol] = DriftReport(symbol)

        match = (bt_exit == live_exit) and (bt_state == live_state or not bt_state or not live_state)
        record = DriftRecord(
            symbol=symbol,
            bar_ts_ms=bar_ts_ms,
            bt_exit=bt_exit,
            live_exit=live_exit,
            bt_state=bt_state,
            live_state=live_state,
            match=match,
        )
        self.reports[symbol].add(record)

        report = self.reports[symbol]

        if report.is_freeze and symbol not in self.frozen_symbols:
            self.frozen_symbols.add(symbol)

        return report

    def is_frozen(self, symbol: str) -> bool:
        return symbol in self.frozen_symbols

    def get_report(self, symbol: str) -> DriftReport | None:
        return self.reports.get(symbol)

    def get_all_reports(self) -> dict[str, DriftReport]:
        return self.reports

    def summary(self) -> dict[str, Any]:
        """Generate summary of all drift reports."""
        total_symbols = len(self.reports)
        alert_symbols = [s for s, r in self.reports.items() if r.is_alert]
        frozen_symbols = list(self.frozen_symbols)
        total_checks = sum(r.total_checks for r in self.reports.values())
        total_matches = sum(r.matches for r in self.reports.values())

        return {
            "total_symbols": total_symbols,
            "total_checks": total_checks,
            "total_matches": total_matches,
            "overall_drift_rate": round((1 - total_matches / max(total_checks, 1)) * 100, 2),
            "alert_symbols": alert_symbols,
            "frozen_symbols": frozen_symbols,
            "per_symbol": {s: r.to_dict() for s, r in self.reports.items()},
        }

    def summary_text(self) -> str:
        """Human-readable summary."""
        s = self.summary()
        lines = []
        lines.append(f"Parity Drift Guard Report")
        lines.append(f"=" * 50)
        lines.append(f"Symbols: {s['total_symbols']} | Checks: {s['total_checks']} | "
                     f"Matches: {s['total_matches']} | Drift: {s['overall_drift_rate']:.2f}%")
        lines.append(f"Alerts: {len(s['alert_symbols'])} | Frozen: {len(s['frozen_symbols'])}")

        if s['frozen_symbols']:
            lines.append(f"\nFROZEN: {', '.join(s['frozen_symbols'])}")

        for sym, report in s['per_symbol'].items():
            if report['drift_count'] > 0:
                lines.append(f"\n{sym}: {report['drift_count']} drifts ({report['drift_rate']:.1f}%)")
                for d in report['recent_drifts']:
                    lines.append(f"  {d['symbol']}: bt={d['bt_exit']} live={d['live_exit']}")

        return "\n".join(lines)


def compute_decision_hash(exit_reason: str, state: str, dese_triggered: bool) -> str:
    """Compute a hash of a decision for fast comparison."""
    key = f"{exit_reason}|{state}|{dese_triggered}"
    return hashlib.md5(key.encode()).hexdigest()[:8]
