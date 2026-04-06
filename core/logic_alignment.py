"""
Unified Logic Alignment Layer.

Computes signal masks from physics snapshots:
- Vacuum detection (high Omega + volume shrink)
- Edge/trigger zone detection (price near 4H extremes)
- Event mode (RVR: entity > 3x avg)
- Signal generation: BUY_SINGULARITY / SELL_SINGULARITY / GRINDER / EVENT_MODE
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from core.physics_engine import PhysicsSnapshot
from core.truth import (
    EDGE_THRESHOLD,
    EVENT_ENTITY_RATIO,
    GRINDER_OMEGA_MAX,
    OMEGA_VACUUM_THRESHOLD,
    SL_PERCENT,
    VOLUME_SHRINK_RATIO,
)


class SignalType(str, Enum):
    """Signal types in priority order."""
    NONE = "NONE"
    EVENT_MODE = "EVENT_MODE"
    SELL_SINGULARITY = "SELL_SINGULARITY"
    BUY_SINGULARITY = "BUY_SINGULARITY"
    GRINDER_HIGH = "GRINDER_HIGH"
    GRINDER_LOW = "GRINDER_LOW"


class TradeSide(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"
    NEUTRAL = "NEUTRAL"


@dataclass
class SignalResult:
    """Result of signal computation for a single bar."""
    signal_type: SignalType = SignalType.NONE
    side: TradeSide = TradeSide.NEUTRAL
    signal_unified: int = 0          # -1 sell, 0 none, +1 buy

    # Component flags
    is_vacuum: bool = False
    is_event_rvr: bool = False
    alert_high_4h: bool = False
    alert_low_4h: bool = False
    trigger_zone_4h: bool = False
    truth_vol_shrink: bool = False

    # Prices
    entry_price: float = 0.0
    stop_loss: float = 0.0
    omega: float = 0.0

    @property
    def is_actionable(self) -> bool:
        return self.signal_type not in (SignalType.NONE, SignalType.EVENT_MODE)


def compute_signal(snap: PhysicsSnapshot) -> SignalResult:
    """
    Compute the unified signal from a physics snapshot.

    Priority (top wins):
    1. EVENT_MODE: entity > 3x avg (turbulence, no vacuum reversal)
    2. SELL_SINGULARITY: upper edge + vacuum + not event
    3. BUY_SINGULARITY: lower edge + vacuum + not event
    4. GRINDER_HIGH: upper edge + low Omega
    5. GRINDER_LOW: lower edge + low Omega
    """
    result = SignalResult(entry_price=snap.close, omega=snap.omega)

    # --- Event RVR check ---
    if snap.entity_avg_24h > 0:
        result.is_event_rvr = snap.entity > EVENT_ENTITY_RATIO * snap.entity_avg_24h

    # --- Volume shrink ---
    if snap.vol_mean_24h > 0:
        result.truth_vol_shrink = snap.volume < VOLUME_SHRINK_RATIO * snap.vol_mean_24h

    # --- Vacuum: high Omega + volume shrink ---
    result.is_vacuum = (snap.omega > OMEGA_VACUUM_THRESHOLD) and result.truth_vol_shrink

    # --- Edge / trigger zone (4H spatial anchors) ---
    if snap.h_max_4h > 0:
        result.alert_high_4h = snap.close >= snap.h_max_4h * (1 - EDGE_THRESHOLD)
    if snap.l_min_4h > 0 and snap.l_min_4h < float("inf"):
        result.alert_low_4h = snap.close <= snap.l_min_4h * (1 + EDGE_THRESHOLD)
    result.trigger_zone_4h = result.alert_high_4h or result.alert_low_4h

    # --- Signal generation (priority cascade) ---
    if result.is_event_rvr:
        result.signal_type = SignalType.EVENT_MODE
        result.side = TradeSide.NEUTRAL
        result.signal_unified = 0
    elif result.alert_high_4h and result.is_vacuum:
        result.signal_type = SignalType.SELL_SINGULARITY
        result.side = TradeSide.SHORT
        result.signal_unified = -1
        result.stop_loss = snap.h_max_4h * (1 + SL_PERCENT)
    elif result.alert_low_4h and result.is_vacuum:
        result.signal_type = SignalType.BUY_SINGULARITY
        result.side = TradeSide.LONG
        result.signal_unified = 1
        result.stop_loss = snap.l_min_4h * (1 - SL_PERCENT)
    elif result.alert_high_4h and snap.omega < GRINDER_OMEGA_MAX:
        result.signal_type = SignalType.GRINDER_HIGH
        result.side = TradeSide.SHORT
        result.signal_unified = -1
        result.stop_loss = snap.h_max_4h * (1 + SL_PERCENT)
    elif result.alert_low_4h and snap.omega < GRINDER_OMEGA_MAX:
        result.signal_type = SignalType.GRINDER_LOW
        result.side = TradeSide.LONG
        result.signal_unified = 1
        result.stop_loss = snap.l_min_4h * (1 - SL_PERCENT)

    return result
