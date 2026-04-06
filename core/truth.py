"""
Global truth constants for the 6-strategy trading system.

All numeric thresholds live here as the single source of truth.
Mirrors the constants from the Singularity Validator (qidianyanzheng) system.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Kline window lengths (in number of 3-minute bars)
# ---------------------------------------------------------------------------
BARS_3M_PER_HOUR = 20
BARS_24H_ON_3M: int = 480          # 24h window for kappa, entity mean, volume mean
BARS_4H_ON_3M: int = 80            # 4h window for spatial anchors (h_max / l_min)
BARS_1H_ON_3M: int = 20            # 1h window for median close
BARS_2H_ON_3M: int = 40            # 2h window for E03 hybrid take-profit
KAPPA_SHORT_BARS: int = 5          # Short-window kappa probe

# ---------------------------------------------------------------------------
# Omega (vacuum) thresholds
# ---------------------------------------------------------------------------
OMEGA_VACUUM_THRESHOLD: float = 2.8     # Omega > this => vacuum candidate
OMEGA_CAP_CLASSIC: float = 3.8          # Classic band upper limit [2.8, 3.8)
GRINDER_OMEGA_MAX: float = 0.4          # Grinder: edge + low Omega

# ---------------------------------------------------------------------------
# Volume & entity ratios
# ---------------------------------------------------------------------------
VOLUME_SHRINK_RATIO: float = 0.4        # V_curr < 0.4 * rolling_mean(V, 480) => shrink
EVENT_ENTITY_RATIO: float = 3.0         # entity > 3 * entity_avg_24h => EVENT_MODE

# ---------------------------------------------------------------------------
# Spatial edge
# ---------------------------------------------------------------------------
EDGE_THRESHOLD: float = 0.001           # Single-side multiplicative edge (0.1%)

# ---------------------------------------------------------------------------
# E03 stop-loss
# ---------------------------------------------------------------------------
SL_PERCENT: float = 0.003               # 0.3% beyond 4H extreme for SL price

# ---------------------------------------------------------------------------
# UTC blacklist hours (weak win-rate windows from 360D fingerprint)
# ---------------------------------------------------------------------------
BLACKLIST_HOURS_UTC: list[int] = [7, 18, 19]

# ---------------------------------------------------------------------------
# Kappa gate experiment defaults
# ---------------------------------------------------------------------------
KAPPA_GATE_PCT_DEFAULT: float = 0.02    # kappa > kappa_roll_mean * (1 + 2%)

# ---------------------------------------------------------------------------
# Omega acceleration gate
# ---------------------------------------------------------------------------
OMEGA_ACCEL_GATE_VAL: float = 0.8       # omega > omega_roll_mean_5 * gate_val

# ---------------------------------------------------------------------------
# Streak cooldown (口径B) per-symbol defaults
# ---------------------------------------------------------------------------
STREAK_COOLDOWN_BTC: tuple[int, int] = (4, 240)   # threshold, cooldown_bars
STREAK_COOLDOWN_DEFAULT: tuple[int, int] = (3, 200)  # ETH/SOL/others
BAR_SECONDS_3M: int = 180               # 3 minutes in seconds

# ---------------------------------------------------------------------------
# ATR stop-loss defaults
# ---------------------------------------------------------------------------
ATR_PERIOD: int = 14
ATR_MULTIPLIER: float = 1.5

# ---------------------------------------------------------------------------
# Position sizing
# ---------------------------------------------------------------------------
DEFAULT_LEVERAGE: int = 30
BASE_POSITION_SIZE: float = 0.1         # Fraction of available balance
MAX_POSITION_SIZE: float = 1.0
EXPONENTIAL_FACTOR: float = 1.0

# ---------------------------------------------------------------------------
# PnL manager tiers
# ---------------------------------------------------------------------------
TIER1_PNL_PCT: float = 0.50             # 50% of expected move => reduce 30%
TIER1_REDUCE_PCT: float = 0.30
TIER2_PNL_PCT: float = 1.00             # 100% of expected move => close all
TIER2_REDUCE_PCT: float = 1.00

# ---------------------------------------------------------------------------
# Dynamic stop-loss (Omega collapse)
# ---------------------------------------------------------------------------
OMEGA_COLLAPSE_THRESHOLD: float = 1.5
OMEGA_COLLAPSE_WINDOW_MIN: int = 3

# ---------------------------------------------------------------------------
# Interceptor pressure gate
# ---------------------------------------------------------------------------
IMPULSE_WINDOW_MINUTES: int = 3
IMPULSE_OMEGA_FROM: float = 1.2
IMPULSE_OMEGA_TO: float = 2.8
IMPULSE_MIN_DELTA_OMEGA: float = 0.12

# ---------------------------------------------------------------------------
# Consistency gate
# ---------------------------------------------------------------------------
CONSISTENCY_OMEGA_HALF_WIDTH: float = 0.06
CONSISTENCY_MIN_SAMPLE_N: int = 200
CONSISTENCY_MIN_WIN_RATE: float = 0.75
CONSISTENCY_LAW_DRIFT_FLOOR: float = 0.60

# ---------------------------------------------------------------------------
# Liquidity gate
# ---------------------------------------------------------------------------
LIQUIDITY_MAX_IMPACT_FRACTION: float = 0.001
LIQUIDITY_MIN_NOTIONAL_USD: float = 500_000

# ---------------------------------------------------------------------------
# Evolution engine
# ---------------------------------------------------------------------------
EVOLUTION_DECAY_THRESHOLD: float = 0.15
EVOLUTION_DOWNWEIGHT_FACTOR: float = 0.82
EVOLUTION_STABILITY_ALPHA: float = 0.85
EVOLUTION_SCORE_FULL: float = 0.995
CERTAINTY_PREMIUM_RESERVE: float = 0.10

# ---------------------------------------------------------------------------
# Trading loop
# ---------------------------------------------------------------------------
POLL_INTERVAL_S: float = 3.0            # Main loop poll interval
HEARTBEAT_INTERVAL_S: float = 30.0
LOCK_TTL_S: float = 3600.0              # 1 hour lock TTL for multi-symbol
