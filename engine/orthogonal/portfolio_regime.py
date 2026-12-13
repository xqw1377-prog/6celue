"""Portfolio-level regime + engine selection (derived layer, not a 5th orthogonal state).

Frozen: docs/PORTFOLIO_REGIME_BASELINE_20260823.md
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

from engine.orthogonal.btc_shock import BTCShockState

if TYPE_CHECKING:
    from engine.orthogonal.permission import OrthogonalPermission
from engine.orthogonal.mr_premise import (
    _impulse_side_24h,
    impulse_still_printing,
    judge_impulse_engine,
)
from engine.orthogonal.coin_trend import CoinTrendMachine, CoinTrendState
from engine.orthogonal.market_breadth import MarketBreadthState
from engine.orthogonal.constants import (
    BREADTH_MIXED,
    BREADTH_RISK_OFF,
    BREADTH_RISK_ON,
    BREADTH_UNKNOWN,
    COIN_DOWN,
    COIN_NONE,
    COIN_UNKNOWN,
    COIN_UP,
    ENGINE_MR,
    ENGINE_NONE,
    ENGINE_TREND,
    ENTRY_BLOCKED,
    ENTRY_FAST_PROBE,
    ENTRY_MR_EDGE,
    ENTRY_NORMAL,
    PHASE_CONFIRMED,
    PHASE_FAST_TRANSITION,
    PHASE_OBSERVING,
    PHASE_REJECTED,
    PHASE_SHOCK,
    PORTFOLIO_RULE_VERSION,
    PR_MAJOR_TREND_DOWN,
    PR_MAJOR_TREND_UP,
    PR_RANGE,
    PR_TRANSITION,
    PR_TREND_DOWN,
    PR_TREND_UP,
    PR_UNKNOWN,
    SHOCK_DOWN,
    SHOCK_NORMAL,
    SHOCK_UP,
    SIDE_LONG,
    SIDE_NONE,
    SIDE_SHORT,
    SRC_FAST,
    SRC_SLOW,
    env_float,
    env_int,
    env_truthy,
    is_btc_symbol,
    p1_enabled,
    portfolio_enforce_enabled,
    BIAS_CLEAR_DOWN,
    BIAS_CLEAR_UP,
    BIAS_NONE,
    BIAS_STRONG_DOWN,
    BIAS_STRONG_UP,
    BIAS_TREND_GRADE,
    BIAS_UNKNOWN,
    BIAS_WEAK,
    BIAS_WEAK_DOWN,
    BIAS_WEAK_UP,
    BTC_Q_READY,
    REASON_BREADTH_DETERIORATING,
    REASON_BTC_DATA_UNKNOWN,
    REASON_INSUFFICIENT_COVERAGE,
    REASON_BREADTH_COVERAGE_INSUFFICIENT,
    REASON_STARTUP_WARMUP_INCOMPLETE,
    SHOCK_UNKNOWN,
)

ELIGIBLE = "ELIGIBLE"
BLOCKED = "BLOCKED"


@dataclass(frozen=True)
class ConservativeEvidence:
    """Upstream vol-expansion evidence from RegimeOverlay.

    Not a second open gate: confirmed TREND stays TREND at FULL size.
    RANGE/weak stays RANGE (REDUCED). Only UNKNOWN evidence can force
    PortfolioEngine=NONE.
    """

    recommended: bool = False
    unknown: bool = False
    rv_ratio: float = 0.0
    reason_codes: tuple[str, ...] = ()


@dataclass
class CoinDistribution:
    n_up: int = 0
    n_down: int = 0
    n_none: int = 0
    n_unknown: int = 0

    @property
    def n_votes(self) -> int:
        return self.n_up + self.n_down + self.n_none + self.n_unknown

    @property
    def n_trending(self) -> int:
        return self.n_up + self.n_down

    @property
    def trend_participation(self) -> float:
        n = self.n_votes
        return (self.n_trending / n) if n > 0 else 0.0

    @property
    def same_direction_ratio(self) -> float:
        n = self.n_votes
        if n <= 0:
            return 0.0
        return max(self.n_up, self.n_down) / n

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PortfolioBridgeState:
    effective_engine: str = ENGINE_NONE
    effective_regime: str = PR_TRANSITION
    portfolio_direction: str = SIDE_NONE
    confirmation_source: str = SRC_SLOW
    confirmation_phase: str = ""
    bridge_remaining: int = 0
    bridge_from: str = ""
    bridge_to: str = ""
    mixed_confirm_bars: int = 0
    directional_bias: str = BIAS_NONE
    pending_bias: str = BIAS_NONE
    bias_streak: int = 0
    effective_at: float = 0.0
    state_version: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> PortfolioBridgeState:
        d = d or {}
        return cls(
            effective_engine=str(d.get("effective_engine") or ENGINE_NONE),
            effective_regime=str(d.get("effective_regime") or PR_TRANSITION),
            portfolio_direction=str(d.get("portfolio_direction") or SIDE_NONE),
            confirmation_source=str(d.get("confirmation_source") or SRC_SLOW),
            confirmation_phase=str(d.get("confirmation_phase") or ""),
            bridge_remaining=int(d.get("bridge_remaining") or 0),
            bridge_from=str(d.get("bridge_from") or ""),
            bridge_to=str(d.get("bridge_to") or ""),
            mixed_confirm_bars=int(d.get("mixed_confirm_bars") or 0),
            directional_bias=str(d.get("directional_bias") or BIAS_NONE),
            pending_bias=str(d.get("pending_bias") or BIAS_NONE),
            bias_streak=int(d.get("bias_streak") or 0),
            effective_at=float(d.get("effective_at") or 0.0),
            state_version=str(d.get("state_version") or ""),
        )


@dataclass(frozen=True)
class PortfolioDecision:
    portfolio_regime: str
    portfolio_engine: str
    portfolio_direction: str
    confirmation_source: str
    confirmation_phase: str
    raw_regime: str
    effective_at: float
    reason_codes: tuple[str, ...]
    state_version: str
    bridge_remaining: int = 0
    coin_distribution: CoinDistribution | None = None
    size_mode: str = "FULL"
    major_trend_event_id: str = ""
    major_trend_state: str = ""
    aligned_symbols: tuple[str, ...] = ()
    directional_bias: str = BIAS_NONE

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["reason_codes"] = list(self.reason_codes)
        if self.coin_distribution is not None:
            d["coin_distribution"] = self.coin_distribution.to_dict()
        d["aligned_symbols"] = list(self.aligned_symbols)
        return d


@dataclass(frozen=True)
class SymbolEligibility:
    symbol: str
    eligible: str
    allowed_direction: str
    entry_mode: str
    position_multiplier: float
    block_reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["block_reasons"] = list(self.block_reasons)
        return d


def compute_coin_distribution(coins: dict[str, CoinTrendMachine]) -> CoinDistribution:
    """Count CoinTrend on the trading universe only.

    BTC is the orthogonal reference/observer, not a book vote. Breadth already
    excludes it. Counting a BTCUSDT CoinTrend stuck at UNKNOWN as n_unknown=1
    was freezing the entire book (core_unknown) for hours with no new opens.
    """
    dist = CoinDistribution()
    for m in coins.values():
        sym = str(getattr(m, "symbol", "") or getattr(getattr(m, "state", None), "symbol", "") or "")
        if is_btc_symbol(sym):
            continue
        st = str(getattr(m.state, "state", "") or "")
        if st == COIN_UP:
            dist.n_up += 1
        elif st == COIN_DOWN:
            dist.n_down += 1
        elif st == COIN_UNKNOWN:
            dist.n_unknown += 1
        else:
            dist.n_none += 1
    return dist


def _conservative_enforce_on() -> bool:
    return env_truthy("V5_REGIME_CONSERVATIVE_ENFORCE", "0")


def _regime_to_engine(regime: str) -> str:
    r = str(regime or "").upper()
    if r in {PR_TREND_UP, PR_TREND_DOWN, PR_MAJOR_TREND_UP, PR_MAJOR_TREND_DOWN}:
        return ENGINE_TREND
    if r == PR_RANGE:
        return ENGINE_MR
    return ENGINE_NONE


def _regime_direction(regime: str) -> str:
    r = str(regime or "").upper()
    if r in {PR_TREND_UP, PR_MAJOR_TREND_UP}:
        return SIDE_LONG
    if r in {PR_TREND_DOWN, PR_MAJOR_TREND_DOWN}:
        return SIDE_SHORT
    return SIDE_NONE


def _slow_confirmed(breadth: MarketBreadthState) -> bool:
    return (
        str(breadth.confirmation_phase or "") == PHASE_CONFIRMED
        and str(breadth.confirmation_source or "") == SRC_SLOW
    )


def _fast_confirmed(breadth: MarketBreadthState) -> bool:
    return p1_enabled() and (
        str(breadth.confirmation_source or "") == SRC_FAST
        and str(breadth.confirmation_phase or "") == PHASE_CONFIRMED
    )


def _shock_blocks_new(shock: BTCShockState) -> bool:
    if shock.state == SHOCK_NORMAL:
        return False
    if shock.phase == PHASE_CONFIRMED:
        return False
    return shock.state in {SHOCK_UP, SHOCK_DOWN} and shock.phase in {
        PHASE_SHOCK, PHASE_OBSERVING, PHASE_FAST_TRANSITION, "SHOCK",
    }


def _consensus_conflict(dist: CoinDistribution) -> bool:
    min_each = env_int("V5_PORTFOLIO_CONFLICT_MIN_EACH", 3)
    return dist.n_up >= min_each and dist.n_down >= min_each


def _coin_trend_majority_up(dist: CoinDistribution) -> bool:
    min_up = env_int("V5_PORTFOLIO_TREND_MIN_UP", 4)
    ratio = env_float("V5_PORTFOLIO_TREND_DOM_RATIO", 0.55)
    if dist.n_up < min_up or dist.n_up < dist.n_down:
        return False
    if dist.n_votes > 0 and (dist.n_up / dist.n_votes) < ratio:
        return False
    return True


def _coin_trend_majority_down(dist: CoinDistribution) -> bool:
    min_dn = env_int("V5_PORTFOLIO_TREND_MIN_DOWN", 4)
    ratio = env_float("V5_PORTFOLIO_TREND_DOM_RATIO", 0.55)
    if dist.n_down < min_dn or dist.n_down < dist.n_up:
        return False
    # One-sided DOWN (n_up==0): min_dn floor; NONE must not dilute vs 0.55.
    # Live 2026-08-29: 0 UP / 7 DOWN / 16 NONE -> 7/23=0.304 never fired.
    # Keep 0.55 majority only when BOTH sides exist (n_up>0 and n_down>0).
    if dist.n_up > 0 and dist.n_votes > 0 and (dist.n_down / dist.n_votes) < ratio:
        return False
    return True


def _weak_bias_from_dist(dist: CoinDistribution) -> str:
    """WEAK_UP/DOWN only with sample, margin, and participation. 9/14 is not enough."""
    unknown_max = env_float("V5_WEAK_BIAS_UNKNOWN_MAX", 0.35)
    min_valid = env_int("V5_WEAK_BIAS_MIN_VALID", 12)
    min_trending = env_int("V5_WEAK_BIAS_MIN_TRENDING", 8)
    min_part = env_float("V5_WEAK_BIAS_MIN_PARTICIPATION", 0.45)
    min_margin = env_float("V5_WEAK_BIAS_MIN_MARGIN", 0.18)
    n_votes = int(dist.n_votes or 0)
    valid = int(dist.n_up + dist.n_down + dist.n_none)
    trending = int(dist.n_up + dist.n_down)
    if n_votes <= 0 or valid < min_valid or trending < min_trending:
        return BIAS_NONE
    if n_votes > 0 and (dist.n_unknown / n_votes) > unknown_max:
        return BIAS_NONE
    if (trending / valid) < min_part:
        return BIAS_NONE
    up_share = dist.n_up / valid
    dn_share = dist.n_down / valid
    if dn_share - up_share >= min_margin and dist.n_down >= dist.n_up:
        return BIAS_WEAK_DOWN
    if up_share - dn_share >= min_margin and dist.n_up >= dist.n_down:
        return BIAS_WEAK_UP
    return BIAS_NONE


def _weak_bias_from_breadth(breadth: MarketBreadthState) -> str:
    """RANGE lean follows confirmed 4h/8h return votes, not sticky 4H CoinTrend.

    RISK_OFF/MIXED down-majority must not keep WEAK_UP. Does not grant TREND.
    MIXED with thin samples falls back to CoinTrend (caller).
    """
    if str(breadth.confirmation_phase or "") != PHASE_CONFIRMED:
        return BIAS_NONE
    st = str(breadth.state or "").upper()
    if st not in {BREADTH_RISK_OFF, BREADTH_RISK_ON, BREADTH_MIXED}:
        return BIAS_NONE
    n = int(breadth.n_votes or 0)
    n_up = int(breadth.n_up or 0)
    n_dn = int(breadth.n_down or 0)
    min_valid = env_int("V5_BREADTH_WEAK_BIAS_MIN_VALID", 8)
    min_trending = env_int("V5_BREADTH_WEAK_BIAS_MIN_TRENDING", 4)
    min_margin = env_float("V5_WEAK_BIAS_MIN_MARGIN", 0.18)
    min_part = env_float("V5_WEAK_BIAS_MIN_PARTICIPATION", 0.45)
    trending = n_up + n_dn
    if n < min_valid or trending < min_trending:
        return BIAS_NONE
    if (trending / n) < min_part:
        return BIAS_NONE
    up_share = n_up / n
    dn_share = n_dn / n
    if dn_share - up_share >= min_margin and n_dn >= n_up:
        return BIAS_WEAK_DOWN
    if up_share - dn_share >= min_margin and n_up >= n_dn:
        return BIAS_WEAK_UP
    return BIAS_NONE


def _range_weak_bias(dist: CoinDistribution, breadth: MarketBreadthState | None = None) -> str:
    if breadth is not None:
        bb = _weak_bias_from_breadth(breadth)
        if bb in BIAS_WEAK:
            return bb
    return _weak_bias_from_dist(dist)


def _bias_from_regime(
    raw: str,
    dist: CoinDistribution,
    breadth: MarketBreadthState | None = None,
) -> str:
    r = str(raw or "").upper()
    if r == PR_UNKNOWN:
        return BIAS_UNKNOWN
    if r == PR_MAJOR_TREND_UP:
        return BIAS_STRONG_UP
    if r == PR_MAJOR_TREND_DOWN:
        return BIAS_STRONG_DOWN
    if r == PR_TREND_UP:
        return BIAS_CLEAR_UP
    if r == PR_TREND_DOWN:
        return BIAS_CLEAR_DOWN
    if r == PR_RANGE:
        return _range_weak_bias(dist, breadth)
    return BIAS_NONE


def _sticky_bias(bridge: PortfolioBridgeState, raw_bias: str) -> str:
    """CLEAR/STRONG/UNKNOWN follow regime immediately.

    A new WEAK_UP or WEAK_DOWN applies on the first bar: 多转空 and 空转多
    must not sit on the old header while 4H CoinTrend lags 4h/8h breadth.
    NONE→WEAK is the same (reversal that passed through a flat bar).
    Dropping a lean (WEAK→NONE) still needs 2 bars. Does not grant TREND.
    """
    need = env_int("V5_WEAK_BIAS_PERSIST", 2)
    raw = str(raw_bias or BIAS_NONE).upper() or BIAS_NONE
    if raw in BIAS_TREND_GRADE or raw == BIAS_UNKNOWN:
        bridge.pending_bias = raw
        bridge.bias_streak = 0
        bridge.directional_bias = raw
        return raw
    prev = str(bridge.directional_bias or BIAS_NONE).upper() or BIAS_NONE
    if prev in BIAS_TREND_GRADE:
        bridge.pending_bias = raw
        bridge.bias_streak = 1
        bridge.directional_bias = raw if raw in BIAS_WEAK else BIAS_NONE
        return str(bridge.directional_bias or BIAS_NONE)
    if raw in BIAS_WEAK and raw != prev:
        bridge.pending_bias = raw
        bridge.bias_streak = need
        bridge.directional_bias = raw
        return raw
    pending = str(bridge.pending_bias or "").upper() or BIAS_NONE
    if raw == pending:
        bridge.bias_streak = int(bridge.bias_streak or 0) + 1
    else:
        bridge.pending_bias = raw
        bridge.bias_streak = 1
    if int(bridge.bias_streak or 0) >= need:
        bridge.directional_bias = raw
    return str(bridge.directional_bias or BIAS_NONE)


def _trend_consensus_up(dist: CoinDistribution, breadth: MarketBreadthState) -> bool:
    if not _coin_trend_majority_up(dist):
        return False
    if breadth.median_ret < -env_float("V5_PORTFOLIO_MEDIAN_RET_MIN", 0.0):
        return False
    return True


def _trend_consensus_down(dist: CoinDistribution, breadth: MarketBreadthState) -> bool:
    if not _coin_trend_majority_down(dist):
        return False
    if breadth.median_ret > env_float("V5_PORTFOLIO_MEDIAN_RET_MAX", 0.0):
        return False
    return True


def _mixed_range_conditions(
    *,
    breadth: MarketBreadthState,
    shock: BTCShockState,
    dist: CoinDistribution,
    bridge: PortfolioBridgeState,
) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    if breadth.state not in {BREADTH_MIXED, BREADTH_RISK_ON, BREADTH_RISK_OFF}:
        return False, ["not_range_breadth"]
    if shock.state != SHOCK_NORMAL:
        return False, ["shock_not_normal"]
    if str(breadth.confirmation_phase or "") == PHASE_FAST_TRANSITION:
        return False, ["in_fast_transition"]
    if _consensus_conflict(dist):
        return False, ["trend_diffusion_conflict"]
    diffusion_min = env_float("V5_PORTFOLIO_DIFFUSION_BLOCK", 0.45)
    if dist.same_direction_ratio >= diffusion_min and dist.trend_participation >= 0.35:
        return False, ["trend_diffusion_active"]
    none_ratio = env_float("V5_PORTFOLIO_NONE_MAJORITY", 0.50)
    if dist.n_votes > 0 and (dist.n_none / dist.n_votes) < none_ratio:
        return False, ["insufficient_none_coins"]
    vol_expand = env_float("V5_PORTFOLIO_VOL_EXPAND", 0.06)
    if abs(float(breadth.median_ret or 0.0)) >= vol_expand and dist.trend_participation >= 0.40:
        return False, ["vol_expanding"]
    need_bars = env_int("V5_PORTFOLIO_RANGE_CONFIRM_BARS", 5)
    if bridge.mixed_confirm_bars < need_bars:
        return False, [f"range_confirm_wait={bridge.mixed_confirm_bars}/{need_bars}"]
    reasons.append("mixed_range_confirmed")
    return True, reasons


def _classify_decision_v2(decision_v2: Any) -> tuple[str, str, str, tuple[str, ...]] | None:
    """DecisionEngine v2 is the only engine switch. MR_ACTIVE falls through to 4H."""
    if decision_v2 is None:
        return None
    st = str(getattr(decision_v2, "state", "") or "").upper()
    if not st or st in {"MR_ACTIVE", "UNKNOWN"}:
        return None
    eid = str(getattr(decision_v2, "trend_event_id", "") or "")
    direction = str(getattr(decision_v2, "direction", "") or "").upper()
    extra = (
        f"decision_v2={st}",
        f"major_trend_event={eid}",
        f"trend_level={getattr(decision_v2, 'trend_level', '')}",
    )
    if st == "TREND_SWITCH_CLOSING":
        return PR_TRANSITION, SRC_FAST, PHASE_SHOCK, ("decision_close_barrier",) + extra
    if st == "TREND_CANDIDATE":
        return PR_TRANSITION, SRC_FAST, PHASE_FAST_TRANSITION, ("decision_trend_candidate",) + extra
    if st == "TRANSITION":
        return PR_TRANSITION, SRC_FAST, PHASE_FAST_TRANSITION, ("decision_transition",) + extra
    if st == "SHOCK":
        return PR_TRANSITION, SRC_FAST, PHASE_SHOCK, ("decision_shock_protect",) + extra
    if st in {"TREND_LOW", "TREND_MEDIUM", "TREND_HIGH"}:
        if bool(getattr(decision_v2, "barrier_required", lambda: False)()):
            return PR_TRANSITION, SRC_FAST, PHASE_SHOCK, ("decision_close_barrier",) + extra
        if direction == SIDE_SHORT:
            return PR_MAJOR_TREND_DOWN, SRC_FAST, PHASE_CONFIRMED, ("major_trend_confirmed",) + extra
        return PR_MAJOR_TREND_UP, SRC_FAST, PHASE_CONFIRMED, ("major_trend_confirmed",) + extra
    return None


def _classify_major_trend(major_trend: Any) -> tuple[str, str, str, tuple[str, ...]] | None:
    """Rolling 180s event wins over 4H CoinTrend / 3m shock when data is ready."""
    if major_trend is None:
        return None
    if not bool(getattr(major_trend, "data_ok", False)):
        return None
    st = str(getattr(major_trend, "state", "") or "").upper()
    eid = str(getattr(major_trend, "event_id", "") or "")
    if st in {PR_MAJOR_TREND_UP, "MAJOR_TREND_UP"}:
        return PR_MAJOR_TREND_UP, SRC_FAST, PHASE_CONFIRMED, (
            "major_trend_confirmed", "major_trend_impulse", "major_trend_resonance",
            "major_trend_volume", f"major_trend_event={eid}",
        )
    if st in {PR_MAJOR_TREND_DOWN, "MAJOR_TREND_DOWN"}:
        return PR_MAJOR_TREND_DOWN, SRC_FAST, PHASE_CONFIRMED, (
            "major_trend_confirmed", "major_trend_impulse", "major_trend_resonance",
            "major_trend_volume", f"major_trend_event={eid}",
        )
    if st in {"ISOLATED_SHOCK", "SHOCK"}:
        return PR_TRANSITION, SRC_FAST, PHASE_SHOCK, (
            "major_trend_isolated_shock", f"major_trend_event={eid}",
        )
    if st == "TRANSITION":
        return PR_TRANSITION, SRC_FAST, PHASE_FAST_TRANSITION, (
            "major_trend_no_volume", f"major_trend_event={eid}",
        )
    return None


def classify_raw_portfolio(
    *,
    breadth: MarketBreadthState,
    shock: BTCShockState,
    dist: CoinDistribution,
    bridge: PortfolioBridgeState,
    deteriorating: bool = False,
    btc_quality: str | None = None,
    last_btc_ts: int | None = None,
    coverage_ok: bool = True,
    startup_warmup_ok: bool = True,
    conservative: ConservativeEvidence | None = None,
    major_trend: Any = None,
    decision_v2: Any = None,
) -> tuple[str, str, str, tuple[str, ...]]:
    """Return raw_regime, confirmation_source, confirmation_phase, reason_codes."""
    reasons: list[str] = []
    cons = conservative or ConservativeEvidence()
    cons_on = bool(cons.recommended) and _conservative_enforce_on()
    dec_raw = _classify_decision_v2(decision_v2)
    if dec_raw is not None:
        return dec_raw
    mt_raw = _classify_major_trend(major_trend)
    if mt_raw is not None:
        return mt_raw

    if startup_warmup_ok is False:
        return PR_UNKNOWN, SRC_SLOW, breadth.confirmation_phase, (REASON_STARTUP_WARMUP_INCOMPLETE,)

    if last_btc_ts is not None and int(last_btc_ts) <= 0:
        return PR_UNKNOWN, SRC_SLOW, breadth.confirmation_phase, (REASON_BTC_DATA_UNKNOWN,)
    if btc_quality and str(btc_quality).upper() != BTC_Q_READY:
        return PR_UNKNOWN, SRC_SLOW, breadth.confirmation_phase, (REASON_BTC_DATA_UNKNOWN,)
    if cons.unknown and _conservative_enforce_on():
        return PR_UNKNOWN, SRC_SLOW, breadth.confirmation_phase, ("conservative_data_unknown",)

    if coverage_ok is False:
        return PR_UNKNOWN, SRC_SLOW, breadth.confirmation_phase, (
            REASON_BREADTH_COVERAGE_INSUFFICIENT, REASON_INSUFFICIENT_COVERAGE,
        )

    if str(getattr(shock, "state", "") or "") == SHOCK_UNKNOWN:
        return PR_UNKNOWN, SRC_SLOW, getattr(shock, "phase", "") or breadth.confirmation_phase, ("shock_unknown",)

    if deteriorating or bool(getattr(breadth, "deteriorating", False)):
        return PR_TRANSITION, SRC_SLOW, breadth.confirmation_phase, (REASON_BREADTH_DETERIORATING,)

    if breadth.state == BREADTH_UNKNOWN or dist.n_unknown > 0:
        return PR_UNKNOWN, SRC_SLOW, breadth.confirmation_phase, ("core_unknown",)

    if _shock_blocks_new(shock):
        return PR_TRANSITION, SRC_SLOW, shock.phase, ("shock_unconfirmed",)
    if cons_on and shock.state in {SHOCK_UP, SHOCK_DOWN}:
        return PR_TRANSITION, SRC_SLOW, shock.phase, ("shock_conservative_protect",)

    if str(breadth.confirmation_phase or "") in {PHASE_REJECTED, PHASE_FAST_TRANSITION}:
        return PR_TRANSITION, breadth.confirmation_source, breadth.confirmation_phase, (
            f"phase={breadth.confirmation_phase}",
        )

    fast_ok = _fast_confirmed(breadth)
    slow_ok = _slow_confirmed(breadth)

    if fast_ok and breadth.state == BREADTH_RISK_ON and _trend_consensus_up(dist, breadth):
        reasons.extend(["fast_confirmed_up", "breadth_risk_on"])
        return PR_TREND_UP, SRC_FAST, PHASE_CONFIRMED, tuple(reasons)

    if fast_ok and breadth.state == BREADTH_RISK_OFF and _trend_consensus_down(dist, breadth):
        reasons.extend(["fast_confirmed_down", "breadth_risk_off"])
        return PR_TREND_DOWN, SRC_FAST, PHASE_CONFIRMED, tuple(reasons)

    if slow_ok and breadth.state == BREADTH_RISK_ON and _trend_consensus_up(dist, breadth):
        reasons.extend(["slow_confirmed_up", "breadth_risk_on"])
        return PR_TREND_UP, SRC_SLOW, PHASE_CONFIRMED, tuple(reasons)

    if slow_ok and breadth.state == BREADTH_RISK_OFF and _trend_consensus_down(dist, breadth):
        reasons.extend(["slow_confirmed_down", "breadth_risk_off"])
        return PR_TREND_DOWN, SRC_SLOW, PHASE_CONFIRMED, tuple(reasons)

    if breadth.state in {BREADTH_MIXED, BREADTH_RISK_ON, BREADTH_RISK_OFF}:
        # Frozen matrix (not MIXED+majority-UP flatten):
        # coverage already gated; deteriorating already NONE; then
        # long/short conflict -> NONE; UP/DOWN consensus + stable -> TREND_*
        # REDUCED size; no consensus + confirmed range -> MR; else TRANSITION.
        # RISK_ON/OFF without CoinTrend consensus is the same hole as MIXED:
        # 22 NONE + 1 UP must not sit in no_portfolio_consensus for hours.
        # 72h must not be the sole driver: deteriorating / coverage / conflict
        # already vetoed above. CurrentEntryGate still vetoes per-coin 8h/1d.
        if _consensus_conflict(dist):
            return PR_TRANSITION, SRC_SLOW, breadth.confirmation_phase, ("mixed_long_short_conflict",)
        # WEAK_BIAS_MR_HANDOVER_V1: MIXED majority is RANGE + WEAK bias, not TREND.
        ok, mix_reasons = _mixed_range_conditions(
            breadth=breadth, shock=shock, dist=dist, bridge=bridge,
        )
        weak = _weak_bias_from_dist(dist)
        if ok:
            if cons_on:
                mix_reasons = list(mix_reasons) + ["conservative_mr_reduced"]
            extra = list(mix_reasons)
            if weak == BIAS_WEAK_DOWN:
                extra.append("weak_down_bias")
            elif weak == BIAS_WEAK_UP:
                extra.append("weak_up_bias")
            bb = _weak_bias_from_breadth(breadth)
            if bb in BIAS_WEAK:
                extra.append("range_bias_from_breadth")
                extra.append(f"breadth_bias={bb}")
            return PR_RANGE, SRC_SLOW, breadth.confirmation_phase, tuple(extra)
        if weak in BIAS_WEAK:
            reasons.extend(["mixed_range_with_weak_bias", f"weak_bias={weak}", "mixed_diffusion_stays_mr"])
            bb = _weak_bias_from_breadth(breadth)
            if bb in BIAS_WEAK:
                reasons.append("range_bias_from_breadth")
                reasons.append(f"breadth_bias={bb}")
            reasons.extend(list(mix_reasons or ()))
            if cons_on:
                reasons.append("conservative_reduce_no_chase")
            return PR_RANGE, SRC_SLOW, breadth.confirmation_phase, tuple(reasons)
        return PR_TRANSITION, SRC_SLOW, breadth.confirmation_phase, tuple(mix_reasons or ["mixed_unstable"])

    if _consensus_conflict(dist):
        return PR_TRANSITION, SRC_SLOW, breadth.confirmation_phase, ("breadth_coin_conflict",)

    if breadth.state == BREADTH_RISK_ON and not slow_ok:
        return PR_TRANSITION, SRC_SLOW, breadth.confirmation_phase, ("risk_on_await_slow_confirm",)

    if breadth.state == BREADTH_RISK_OFF and not slow_ok:
        return PR_TRANSITION, SRC_SLOW, breadth.confirmation_phase, ("risk_off_await_slow_confirm",)

    return PR_TRANSITION, SRC_SLOW, breadth.confirmation_phase, ("no_portfolio_consensus",)


def _bridge_bars(source: str) -> int:
    if str(source or "") == SRC_FAST:
        return max(1, env_int("V5_PORTFOLIO_BRIDGE_BARS_FAST", 2))
    return max(1, env_int("V5_PORTFOLIO_BRIDGE_BARS", 5))


class PortfolioRegimeClassifier:
    """Global portfolio engine with mandatory NONE bridge between TREND and MR."""

    def __init__(self, state: PortfolioBridgeState | None = None) -> None:
        self.state = state or PortfolioBridgeState()

    def to_persist(self) -> dict[str, Any]:
        return self.state.to_dict()

    def load_persist(self, d: dict[str, Any] | None) -> None:
        self.state = PortfolioBridgeState.from_dict(d)

    def update(
        self,
        *,
        breadth: MarketBreadthState,
        shock: BTCShockState,
        coins: dict[str, CoinTrendMachine],
        bar_ts_ms: int = 0,
        deteriorating: bool = False,
        btc_quality: str | None = None,
        last_btc_ts: int | None = None,
        coverage_ok: bool = True,
        startup_warmup_ok: bool = True,
        conservative: ConservativeEvidence | None = None,
        major_trend: Any = None,
        decision_v2: Any = None,
        btc_ret_24h: float = 0.0,
        btc_ret_4h: float = 0.0,
        reversal_phase: str = "",
        reversal_direction: str = "",
        reversal_state: str = "",
        reversal_disp_pct: float = 0.0,
        h1_last_ret: float = 0.0,
        h1_known: bool = False,
        ohlcv_3m: list | None = None,
    ) -> PortfolioDecision:
        dist = compute_coin_distribution(coins)
        raw, src, phase, raw_reasons = classify_raw_portfolio(
            breadth=breadth, shock=shock, dist=dist, bridge=self.state,
            deteriorating=deteriorating or bool(getattr(breadth, "deteriorating", False)),
            btc_quality=btc_quality,
            last_btc_ts=last_btc_ts,
            coverage_ok=coverage_ok,
            startup_warmup_ok=startup_warmup_ok,
            conservative=conservative,
            major_trend=major_trend,
            decision_v2=decision_v2,
        )
        desired_engine = _regime_to_engine(raw)
        desired_dir = _regime_direction(raw)
        if (
            REASON_BTC_DATA_UNKNOWN in raw_reasons
            or REASON_BREADTH_DETERIORATING in raw_reasons
            or REASON_INSUFFICIENT_COVERAGE in raw_reasons
            or REASON_BREADTH_COVERAGE_INSUFFICIENT in raw_reasons
            or REASON_STARTUP_WARMUP_INCOMPLETE in raw_reasons
            or raw == PR_UNKNOWN
        ):
            desired_engine = ENGINE_NONE
            desired_dir = SIDE_NONE
        size_mode = "REDUCED" if any(
            r in raw_reasons for r in (
                "mixed_up_consensus_reduced",
                "mixed_down_consensus_reduced",
                "conservative_reduce_no_chase",
                "conservative_mr_reduced",
                "weak_down_bias",
                "weak_up_bias",
                "mixed_range_with_weak_bias",
            )
        ) else "FULL"
        raw_bias = _bias_from_regime(raw, dist, breadth)
        bias = _sticky_bias(self.state, raw_bias)
        if bias in BIAS_WEAK or raw_bias in BIAS_WEAK:
            size_mode = "REDUCED"

        # Range confirmation counter: MIXED or RISK_* with no trend consensus.
        # Resetting on every MIXED↔RISK_OFF flicker kept wait=0/5 all night.
        if (
            breadth.state in {BREADTH_MIXED, BREADTH_RISK_ON, BREADTH_RISK_OFF}
            and not _consensus_conflict(dist)
            and dist.same_direction_ratio < env_float("V5_PORTFOLIO_DIFFUSION_BLOCK", 0.45)
        ):
            self.state.mixed_confirm_bars = min(
                self.state.mixed_confirm_bars + 1,
                env_int("V5_PORTFOLIO_RANGE_CONFIRM_BARS", 5) + 5,
            )
        else:
            self.state.mixed_confirm_bars = 0

        instant = raw in {PR_MAJOR_TREND_UP, PR_MAJOR_TREND_DOWN}
        eff_engine, bridge_rem, bridge_reasons = self._apply_bridge(
            desired_engine=desired_engine,
            confirmation_source=src,
            instant=instant,
        )

        if eff_engine == desired_engine and raw != PR_TRANSITION:
            eff_regime = raw
        elif eff_engine == ENGINE_NONE:
            eff_regime = PR_TRANSITION
        else:
            eff_regime = self.state.effective_regime
            if eff_engine == ENGINE_TREND:
                if raw in {PR_MAJOR_TREND_UP, PR_MAJOR_TREND_DOWN}:
                    eff_regime = raw
                else:
                    eff_regime = PR_TREND_UP if desired_dir == SIDE_LONG else PR_TREND_DOWN
            elif eff_engine == ENGINE_MR:
                eff_regime = PR_RANGE

        impulse = judge_impulse_engine(
            float(btc_ret_24h or 0.0),
            ohlcv_3m=ohlcv_3m,
        )
        if impulse.mode == "4H_REVERSAL":
            eff_engine = ENGINE_MR
            eff_regime = PR_RANGE
            desired_dir = SIDE_NONE
            bias = BIAS_NONE
            size_mode = "FULL"
            bridge_rem = 0
            self.state.bridge_remaining = 0
            self.state.bridge_from = ""
            self.state.bridge_to = ""
            self.state.directional_bias = BIAS_NONE
            self.state.pending_bias = BIAS_NONE
            self.state.bias_streak = 0
            raw_reasons = list(raw_reasons) + [
                f"post_impulse_4h_reversal(stalled={impulse.stalled_side})"
            ]
        elif impulse.mode == "NEW_TREND" and impulse.trend_side in {"UP", "DOWN"}:
            up = impulse.trend_side == "UP"
            eff_engine = ENGINE_TREND
            eff_regime = PR_TREND_UP if up else PR_TREND_DOWN
            desired_dir = SIDE_LONG if up else SIDE_SHORT
            bias = BIAS_CLEAR_UP if up else BIAS_CLEAR_DOWN
            size_mode = "FULL"
            bridge_rem = 0
            self.state.bridge_remaining = 0
            self.state.bridge_from = ""
            self.state.bridge_to = ""
            self.state.directional_bias = bias
            self.state.pending_bias = BIAS_NONE
            self.state.bias_streak = 0
            raw_reasons = list(raw_reasons) + [
                f"post_impulse_new_trend({impulse.trend_side})"
            ]
        elif eff_engine == ENGINE_MR:
            # 24h only names the fast move. The book keeps that side only while
            # the latest 3m window is still printing it. A pause does not.
            side = _impulse_side_24h(float(btc_ret_24h or 0.0))
            aligned = ""
            if side and impulse_still_printing(ohlcv_3m, side):
                aligned = BIAS_WEAK_DOWN if side == "DOWN" else BIAS_WEAK_UP
            if aligned and bias != aligned:
                bias = aligned
                self.state.directional_bias = aligned
                self.state.pending_bias = aligned
                self.state.bias_streak = 0
                raw_reasons = list(raw_reasons) + [
                    f"impulse_still_extending({side})"
                ]

        if eff_engine != self.state.effective_engine:
            self.state.effective_at = time.time()
        self.state.effective_engine = eff_engine
        self.state.effective_regime = eff_regime
        self.state.portfolio_direction = desired_dir if eff_engine == ENGINE_TREND else SIDE_NONE
        self.state.confirmation_source = src
        self.state.confirmation_phase = phase
        self.state.bridge_remaining = bridge_rem

        ver = (
            f"{PORTFOLIO_RULE_VERSION}|{int(bar_ts_ms or 0)}|{raw}|{eff_engine}|"
            f"{bias}|{breadth.state}|{shock.state}|{shock.phase}"
        )
        self.state.state_version = ver

        all_reasons = list(raw_reasons) + bridge_reasons
        all_reasons.append(f"directional_bias={bias}")
        all_reasons.append(f"ver={PORTFOLIO_RULE_VERSION}")

        return PortfolioDecision(
            portfolio_regime=eff_regime,
            portfolio_engine=eff_engine,
            portfolio_direction=self.state.portfolio_direction,
            confirmation_source=src,
            confirmation_phase=phase,
            raw_regime=raw,
            effective_at=self.state.effective_at,
            reason_codes=tuple(all_reasons),
            state_version=ver,
            bridge_remaining=bridge_rem,
            coin_distribution=dist,
            size_mode=size_mode,
            major_trend_event_id=str(getattr(major_trend, "event_id", "") or ""),
            major_trend_state=str(getattr(major_trend, "state", "") or ""),
            aligned_symbols=tuple(
                str(x).upper() for x in (getattr(major_trend, "aligned_symbols", ()) or ())
            ),
            directional_bias=bias,
        )

    def _apply_bridge(
        self,
        *,
        desired_engine: str,
        confirmation_source: str,
        instant: bool = False,
    ) -> tuple[str, int, list[str]]:
        cur = str(self.state.effective_engine or ENGINE_NONE)
        want = str(desired_engine or ENGINE_NONE)
        reasons: list[str] = []

        if instant and want == ENGINE_TREND:
            self.state.bridge_remaining = 0
            self.state.bridge_from = ""
            self.state.bridge_to = ""
            reasons.append("major_trend_instant")
            return ENGINE_TREND, 0, reasons

        if want == cur:
            self.state.bridge_remaining = 0
            self.state.bridge_from = ""
            self.state.bridge_to = ""
            return cur, 0, reasons

        if want == ENGINE_NONE:
            self.state.bridge_remaining = 0
            self.state.bridge_from = ""
            self.state.bridge_to = ""
            reasons.append("bridge_to_none")
            return ENGINE_NONE, 0, reasons

        if cur == ENGINE_NONE:
            reasons.append(f"adopt_engine={want}")
            return want, 0, reasons

        # Forbidden direct TREND <-> MR
        if {cur, want} == {ENGINE_TREND, ENGINE_MR}:
            if self.state.bridge_remaining <= 0:
                bars = _bridge_bars(confirmation_source)
                self.state.bridge_from = cur
                self.state.bridge_to = want
                self.state.bridge_remaining = bars
                reasons.append(f"bridge_start {cur}->{ENGINE_NONE}->{want} bars={bars}")
                return ENGINE_NONE, bars, reasons
            rem = self.state.bridge_remaining - 1
            self.state.bridge_remaining = rem
            if rem <= 0:
                reasons.append(f"bridge_complete->{want}")
                return want, 0, reasons
            reasons.append(f"bridge_wait={rem}")
            return ENGINE_NONE, rem, reasons

        reasons.append(f"engine_switch {cur}->{want}")
        return want, 0, reasons


def filter_symbol_eligibility(
    *,
    symbol: str,
    coin: CoinTrendState,
    portfolio: PortfolioDecision,
    fast_probe_only: bool = False,
    corr_bucket: str = "",
) -> SymbolEligibility:
    sym = str(symbol or "").upper()
    reasons: list[str] = []
    pe = str(portfolio.portfolio_engine or ENGINE_NONE)
    pr = str(portfolio.portfolio_regime or PR_TRANSITION)
    pd = str(portfolio.portfolio_direction or SIDE_NONE)

    if pe == ENGINE_NONE:
        return SymbolEligibility(
            symbol=sym, eligible=BLOCKED, allowed_direction=SIDE_NONE,
            entry_mode=ENTRY_BLOCKED, position_multiplier=0.0,
            block_reasons=("portfolio_engine_none",),
        )

    if coin.state == COIN_UNKNOWN:
        return SymbolEligibility(
            symbol=sym, eligible=BLOCKED, allowed_direction=SIDE_NONE,
            entry_mode=ENTRY_BLOCKED, position_multiplier=0.0,
            block_reasons=("coin_unknown",),
        )

    mixed_mult = env_float("V5_PORTFOLIO_MIXED_TREND_MULT", 0.5)
    full_mult = 1.0
    trend_mult = mixed_mult if str(getattr(portfolio, "size_mode", "FULL") or "FULL") == "REDUCED" else full_mult

    if pe == ENGINE_TREND:
        aligned = {
            str(x).upper()
            for x in (getattr(portfolio, "aligned_symbols", ()) or ())
        }
        mt_up = pr == PR_MAJOR_TREND_UP or str(getattr(portfolio, "major_trend_state", "") or "") == PR_MAJOR_TREND_UP
        mt_dn = pr == PR_MAJOR_TREND_DOWN or str(getattr(portfolio, "major_trend_state", "") or "") == PR_MAJOR_TREND_DOWN
        if (mt_up or mt_dn) and aligned:
            if sym in aligned:
                return SymbolEligibility(
                    symbol=sym, eligible=ELIGIBLE,
                    allowed_direction=SIDE_LONG if mt_up else SIDE_SHORT,
                    entry_mode=ENTRY_FAST_PROBE,
                    position_multiplier=env_float("V5_ORTHO_PROBE_MULT", 0.12),
                    block_reasons=("major_trend_fast_probe",),
                )
            return SymbolEligibility(
                symbol=sym, eligible=BLOCKED, allowed_direction=SIDE_NONE,
                entry_mode=ENTRY_BLOCKED, position_multiplier=0.0,
                block_reasons=("major_trend_not_aligned",),
            )
        if pr == PR_TREND_UP or pd == SIDE_LONG:
            if coin.state == COIN_UP:
                entry = ENTRY_NORMAL
                if portfolio.confirmation_source == SRC_FAST:
                    entry = ENTRY_FAST_PROBE
                return SymbolEligibility(
                    symbol=sym, eligible=ELIGIBLE, allowed_direction=SIDE_LONG,
                    entry_mode=entry, position_multiplier=trend_mult, block_reasons=(),
                )
            if coin.state == COIN_NONE:
                return SymbolEligibility(
                    symbol=sym, eligible=ELIGIBLE, allowed_direction=SIDE_LONG,
                    entry_mode=ENTRY_FAST_PROBE,
                    position_multiplier=env_float("V5_ORTHO_PROBE_MULT", 0.12),
                    block_reasons=("fast_probe_only",),
                )
            if coin.state == COIN_DOWN:
                reasons.append("coin_down_vs_trend_up")
            else:
                reasons.append("coin_not_up")
        elif pr == PR_TREND_DOWN or pd == SIDE_SHORT:
            if coin.state == COIN_DOWN:
                entry = ENTRY_NORMAL
                if portfolio.confirmation_source == SRC_FAST:
                    entry = ENTRY_FAST_PROBE
                return SymbolEligibility(
                    symbol=sym, eligible=ELIGIBLE, allowed_direction=SIDE_SHORT,
                    entry_mode=entry, position_multiplier=trend_mult, block_reasons=(),
                )
            if coin.state == COIN_NONE:
                return SymbolEligibility(
                    symbol=sym, eligible=ELIGIBLE, allowed_direction=SIDE_SHORT,
                    entry_mode=ENTRY_FAST_PROBE,
                    position_multiplier=env_float("V5_ORTHO_PROBE_MULT", 0.12),
                    block_reasons=("fast_probe_only",),
                )
            reasons.append("coin_not_down")
        else:
            reasons.append("portfolio_direction_unclear")
        return SymbolEligibility(
            symbol=sym, eligible=BLOCKED, allowed_direction=SIDE_NONE,
            entry_mode=ENTRY_BLOCKED, position_multiplier=0.0,
            block_reasons=tuple(reasons or ("trend_ineligible",)),
        )

    if pe == ENGINE_MR:
        if coin.state in {COIN_UP, COIN_DOWN}:
            event_trend = env_float("V5_PORTFOLIO_MR_BLOCK_COIN_TREND", 1.0) >= 1.0
            bias = str(getattr(portfolio, "directional_bias", "") or "")
            if event_trend and bias not in BIAS_WEAK:
                return SymbolEligibility(
                    symbol=sym, eligible=BLOCKED, allowed_direction=SIDE_NONE,
                    entry_mode=ENTRY_BLOCKED, position_multiplier=0.0,
                    block_reasons=("mr_block_active_cointrend",),
                )
        if corr_bucket == "HIGH":
            return SymbolEligibility(
                symbol=sym, eligible=BLOCKED, allowed_direction=SIDE_NONE,
                entry_mode=ENTRY_BLOCKED, position_multiplier=0.0,
                block_reasons=("mr_high_corr",),
            )
        return SymbolEligibility(
            symbol=sym, eligible=ELIGIBLE, allowed_direction=SIDE_NONE,
            entry_mode=ENTRY_MR_EDGE, position_multiplier=trend_mult if str(getattr(portfolio, "size_mode", "FULL") or "FULL") == "REDUCED" else 1.0,
            block_reasons=("mr_candidate",),
        )

    return SymbolEligibility(
        symbol=sym, eligible=BLOCKED, allowed_direction=SIDE_NONE,
        entry_mode=ENTRY_BLOCKED, position_multiplier=0.0,
        block_reasons=("unknown_portfolio_engine",),
    )


def eligibility_to_permission(
    *,
    eligibility: SymbolEligibility,
    portfolio: PortfolioDecision,
    coin: CoinTrendState,
    breadth: MarketBreadthState,
    shock: BTCShockState,
    bar_ts_ms: int = 0,
    position_directive: str = "HOLD",
    allow_add: bool = False,
) -> "OrthogonalPermission":
    from engine.orthogonal.permission import OrthogonalPermission

    pe = str(portfolio.portfolio_engine or ENGINE_NONE)
    if eligibility.eligible != ELIGIBLE:
        return OrthogonalPermission(
            allowed_engine=pe,
            allowed_direction=SIDE_NONE,
            entry_mode=ENTRY_BLOCKED,
            max_position_multiplier=0.0,
            allow_add=False,
            position_directive=position_directive,
            reason_codes=tuple(eligibility.block_reasons) + (f"portfolio={portfolio.portfolio_regime}",),
            state_snapshot_version=portfolio.state_version,
        )

    direction = str(eligibility.allowed_direction or SIDE_NONE)
    entry = str(eligibility.entry_mode or ENTRY_BLOCKED)
    mult = float(eligibility.position_multiplier or 0.0)
    reasons = list(eligibility.block_reasons) + list(portfolio.reason_codes)
    reasons.append(f"portfolio_regime={portfolio.portfolio_regime}")
    reasons.append(f"portfolio_engine={pe}")

    if entry == ENTRY_MR_EDGE:
        direction = SIDE_NONE

    return OrthogonalPermission(
        allowed_engine=pe,
        allowed_direction=direction,
        entry_mode=entry,
        max_position_multiplier=mult,
        allow_add=allow_add if pe == ENGINE_MR else (
            entry == ENTRY_NORMAL and "conservative_reduce_no_chase" not in portfolio.reason_codes
        ),
        position_directive=position_directive,
        reason_codes=tuple(reasons),
        state_snapshot_version=portfolio.state_version,
    )
