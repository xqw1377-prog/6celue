"""Capital Exposure Topology - 5+1 multi-book capital system.

Wallet structure:
  10% Reserve (idle, no risk)
  10% Active Capital
    ├── Core Book: 5 positions × 16% each = 80% of active
    └── Tactical Book: 1 position × 20% of active

Exposure = Wallet × 0.5 × W_i × Leverage_i

Key constraints:
  - Total exposure ≤ 12x wallet
  - Tactical leverage cap = 25x
  - Tactical isolation: freeze on 5% loss
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[2]

# ─── Hard Constraints ───
ACTIVE_RATIO = 0.10          # 10% of wallet is active
RESERVE_RATIO = 0.90         # 90% is reserve
CORE_SLOTS = 5               # 5 main positions
TACTICAL_SLOTS = 1           # 1 auxiliary position
TOTAL_SLOTS = CORE_SLOTS + TACTICAL_SLOTS
CORE_WEIGHT = 0.16           # each core = 16% of active (5×16% = 80%)
TACTICAL_WEIGHT = 0.20       # tactical = 20% of active
TACTICAL_LEVERAGE_CAP = 25   # tactical max 25x
CORE_LEVERAGE_MIN = 10       # core min 10x
CORE_LEVERAGE_MAX = 50       # core max 50x
MAX_EXPOSURE_RATIO = 8.0     # max total exposure / wallet (leverage surface provides per-position control)
MAX_CORRELATION = 0.7        # max cross-position correlation
TACTICAL_FREEZE_THRESHOLD = 0.05  # freeze tactical on 5% loss


@dataclass
class PositionSlot:
    """A single position slot in the capital topology."""

    slot_id: str
    book: str              # "CORE" or "TACTICAL"
    symbol: str = ""
    weight: float = 0.0    # fraction of active capital
    leverage: int = 0
    exposure: float = 0.0  # wallet-normalized exposure
    pnl_r: float = 0.0
    active: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot_id": self.slot_id,
            "book": self.book,
            "symbol": self.symbol,
            "weight": round(self.weight, 3),
            "leverage": self.leverage,
            "exposure": round(self.exposure, 2),
            "pnl_r": round(self.pnl_r, 4),
            "active": self.active,
        }


@dataclass
class CapitalTopology:
    """Complete capital exposure topology."""

    wallet: float = 0.0
    reserve: float = 0.0
    active_capital: float = 0.0
    slots: list[PositionSlot] = field(default_factory=list)
    total_exposure: float = 0.0
    exposure_ratio: float = 0.0  # total_exposure / wallet

    @property
    def active_slots(self) -> list[PositionSlot]:
        return [s for s in self.slots if s.active]

    @property
    def core_positions(self) -> list[PositionSlot]:
        return [s for s in self.slots if s.book == "CORE" and s.active]

    @property
    def tactical_position(self) -> PositionSlot | None:
        for s in self.slots:
            if s.book == "TACTICAL" and s.active:
                return s
        return None

    @property
    def utilization(self) -> float:
        """Active capital utilization (0-1)."""
        if self.active_capital <= 0:
            return 0.0
        used = sum(s.weight * self.active_capital for s in self.active_slots)
        return used / self.active_capital

    def to_dict(self) -> dict[str, Any]:
        return {
            "wallet": round(self.wallet, 2),
            "reserve": round(self.reserve, 2),
            "active_capital": round(self.active_capital, 2),
            "total_exposure": round(self.total_exposure, 2),
            "exposure_ratio": round(self.exposure_ratio, 2),
            "utilization": round(self.utilization, 3),
            "active_slots": len(self.active_slots),
            "slots": [s.to_dict() for s in self.slots],
        }


def build_topology(wallet: float) -> CapitalTopology:
    """Build empty capital topology from wallet balance."""
    reserve = wallet * RESERVE_RATIO
    active = wallet * ACTIVE_RATIO

    slots = []
    for i in range(CORE_SLOTS):
        slots.append(PositionSlot(
            slot_id=f"CORE_{i+1}",
            book="CORE",
            weight=CORE_WEIGHT,
        ))
    slots.append(PositionSlot(
        slot_id="TACTICAL_1",
        book="TACTICAL",
        weight=TACTICAL_WEIGHT,
    ))

    return CapitalTopology(
        wallet=wallet,
        reserve=reserve,
        active_capital=active,
        slots=slots,
    )


def allocate_position(
    topology: CapitalTopology,
    symbol: str,
    leverage: int,
    book: str = "CORE",
) -> tuple[CapitalTopology, str]:
    """Allocate a position to the next available slot.

    Enforces:
    - Tactical leverage cap (25x)
    - Total exposure cap (12x wallet)

    Returns:
        (updated_topology, slot_id) or ("", error_reason)
    """
    target_book = book.upper()

    # Enforce tactical leverage cap
    if target_book == "TACTICAL" and leverage > TACTICAL_LEVERAGE_CAP:
        leverage = TACTICAL_LEVERAGE_CAP

    # Find available slot
    for slot in topology.slots:
        if slot.book == target_book and not slot.active:
            # Check if adding this would exceed exposure cap
            new_exposure = topology.active_capital * slot.weight * leverage
            projected_total = topology.total_exposure + new_exposure
            if topology.wallet > 0 and projected_total / topology.wallet > MAX_EXPOSURE_RATIO:
                return topology, f"Exposure cap: would exceed {MAX_EXPOSURE_RATIO}x wallet"

            slot.symbol = symbol
            slot.leverage = leverage
            slot.active = True
            slot.exposure = new_exposure
            topology.total_exposure = sum(s.exposure for s in topology.slots if s.active)
            topology.exposure_ratio = topology.total_exposure / topology.wallet if topology.wallet > 0 else 0
            return topology, slot.slot_id

    return topology, f"No available {target_book} slot"


def release_position(topology: CapitalTopology, symbol: str) -> CapitalTopology:
    """Release a position by symbol."""
    for slot in topology.slots:
        if slot.symbol == symbol and slot.active:
            slot.symbol = ""
            slot.leverage = 0
            slot.exposure = 0.0
            slot.pnl_r = 0.0
            slot.active = False
    topology.total_exposure = sum(s.exposure for s in topology.slots if s.active)
    topology.exposure_ratio = topology.total_exposure / topology.wallet if topology.wallet > 0 else 0
    return topology


def check_constraints(topology: CapitalTopology) -> dict[str, Any]:
    """Check all capital constraints.

    Returns:
        {ok, violations, warnings}
    """
    violations = []
    warnings = []

    # 1. Exposure ratio
    if topology.exposure_ratio > MAX_EXPOSURE_RATIO:
        violations.append(f"Exposure ratio {topology.exposure_ratio:.1f}x > max {MAX_EXPOSURE_RATIO}x")

    # 2. Active capital usage
    if topology.utilization > 1.0:
        violations.append(f"Capital utilization {topology.utilization:.1%} > 100%")

    # 3. Reserve check
    if topology.reserve < topology.wallet * 0.45:
        warnings.append(f"Reserve {topology.reserve:.0f} below 45% of wallet")

    # 4. Slot count
    active = len(topology.active_slots)
    if active > TOTAL_SLOTS:
        violations.append(f"Active positions {active} > max {TOTAL_SLOTS}")

    # 5. Core count
    core_active = len(topology.core_positions)
    if core_active > CORE_SLOTS:
        violations.append(f"Core positions {core_active} > max {CORE_SLOTS}")

    # 6. Tactical leverage cap
    tactical = topology.tactical_position
    if tactical and tactical.leverage > TACTICAL_LEVERAGE_CAP:
        violations.append(f"Tactical leverage {tactical.leverage}x > cap {TACTICAL_LEVERAGE_CAP}x")

    # 7. Tactical isolation: check if tactical loss exceeds threshold
    if tactical and tactical.pnl_r < -TACTICAL_FREEZE_THRESHOLD:
        warnings.append(f"Tactical loss {tactical.pnl_r:.2f}R exceeds {TACTICAL_FREEZE_THRESHOLD:.0%} threshold - should freeze")

    return {
        "ok": len(violations) == 0,
        "violations": violations,
        "warnings": warnings,
    }


def format_topology(topology: CapitalTopology) -> str:
    """Format topology as readable text."""
    lines = []
    lines.append(f"Capital Exposure Topology")
    lines.append(f"{'='*60}")
    lines.append(f"Wallet:     {topology.wallet:>10.2f} USDT")
    lines.append(f"Reserve:    {topology.reserve:>10.2f} ({topology.reserve/topology.wallet:.0%})")
    lines.append(f"Active:     {topology.active_capital:>10.2f} ({topology.active_capital/topology.wallet:.0%})")
    lines.append(f"Exposure:   {topology.total_exposure:>10.2f} ({topology.exposure_ratio:.1f}x wallet)")
    lines.append(f"{'='*60}")

    lines.append(f"{'Slot':12s} {'Book':8s} {'Symbol':12s} {'Weight':>7s} {'Lev':>4s} {'Exposure':>10s} {'PnL':>8s}")
    lines.append("-" * 60)
    for slot in topology.slots:
        if slot.active:
            lines.append(f"{slot.slot_id:12s} {slot.book:8s} {slot.symbol:12s} "
                        f"{slot.weight:>6.0%} {slot.leverage:>4d}x {slot.exposure:>10.2f} {slot.pnl_r:>+8.2f}R")
        else:
            lines.append(f"{slot.slot_id:12s} {slot.book:8s} {'(empty)':12s} "
                        f"{slot.weight:>6.0%} {'---':>4s} {'---':>10s} {'---':>8s}")

    # Constraint check
    check = check_constraints(topology)
    lines.append(f"{'='*60}")
    if check["ok"]:
        lines.append("Constraints: ALL OK")
    else:
        for v in check["violations"]:
            lines.append(f"VIOLATION: {v}")
    for w in check["warnings"]:
        lines.append(f"WARNING: {w}")

    return "\n".join(lines)
