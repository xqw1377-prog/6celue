"""Shared portfolio open gates for live replay and strategy_chain."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.environ.get(name, str(default)) or default))
    except (TypeError, ValueError):
        return int(default)


def normalize_side(side: str) -> str:
    s = str(side or "").upper().strip()
    if s in {"LONG", "BUY"}:
        return "LONG"
    if s in {"SHORT", "SELL"}:
        return "SHORT"
    return ""


def tier_allowed(tier: str, allow_tiers: str) -> bool:
    tr = str(tier or "B").upper().strip() or "B"
    allow = set(str(allow_tiers or "SAB").upper())
    return tr in allow


@dataclass
class PortfolioOpenGate:
    max_total: int = 7
    max_same_direction: int = 4
    allow_tiers: str = "SAB"
    _open: dict[str, str] = field(default_factory=dict)
    reject_counts: dict[str, int] = field(default_factory=dict)

    @classmethod
    def from_env(cls, *, allow_tiers: str = "SAB") -> "PortfolioOpenGate":
        return cls(
            max_total=_env_int("V5_MAX_CONCURRENT_POSITIONS", 7),
            max_same_direction=_env_int("V5_MAX_SAME_DIRECTION", 4),
            allow_tiers=str(allow_tiers or os.environ.get("OPEN_ALLOW_TIERS", "SAB") or "SAB"),
        )

    def _bump(self, reason: str) -> None:
        self.reject_counts[reason] = int(self.reject_counts.get(reason, 0)) + 1

    def can_open(self, symbol: str, side: str, tier: str) -> tuple[bool, str]:
        sym = str(symbol or "").upper().strip()
        sd = normalize_side(side)
        if not sym or not sd:
            return False, "InvalidOpen"
        if sym in self._open:
            return False, "DuplicateSymbol"
        if not tier_allowed(tier, self.allow_tiers):
            return False, "TierGate"
        total = len(self._open)
        if total >= int(self.max_total):
            return False, "MaxTotalPositions"
        same = sum(1 for s in self._open.values() if s == sd)
        if same >= int(self.max_same_direction):
            return False, "MaxSameDirection"
        return True, "OK"

    def register_open(self, symbol: str, side: str) -> None:
        sym = str(symbol or "").upper().strip()
        sd = normalize_side(side)
        if sym and sd:
            self._open[sym] = sd

    def release(self, symbol: str) -> None:
        self._open.pop(str(symbol or "").upper().strip(), None)

    def open_count(self) -> int:
        return len(self._open)

    def same_dir_count(self, side: str) -> int:
        sd = normalize_side(side)
        if not sd:
            return 0
        return sum(1 for s in self._open.values() if s == sd)
