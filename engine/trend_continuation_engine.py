"""Trend continuation entry: Breakout → Pullback → Continuation.

Frozen SPES v6: in STRONG_UP/DOWN the trend world may speak; entries are not
chase-the-print. Observe the first thrust, wait for a controlled pullback,
then enter on resumption.

One TREND open per STRONG residency (no 16-bar re-open while still STRONG).
Pullback/trigger is 4H-scale (4H EMA20/50 + 4H ATR), not 3m 0.4ATR noise.
Alts require BTC/market alignment. Does not place orders by itself.
"""
from __future__ import annotations

import math
import os
import time
from dataclasses import asdict, dataclass
from typing import Any


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError):
        return float(default)


def _safe(v: float, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if math.isnan(x) or math.isinf(x):
        return default
    return x


def _norm_regime(regime: str) -> str:
    s = str(regime or "").upper().strip()
    if s in {"STRONG_UP", "STRONG_UPTREND"}:
        return "STRONG_UP"
    if s in {"STRONG_DOWN", "STRONG_DOWNTREND"}:
        return "STRONG_DOWN"
    return s


def _norm_bias(bias: str) -> str:
    s = str(bias or "").upper().strip()
    if s in {"BUY", "BULL", "BULLISH", "UP", "LONG", "MASTER_LONG"}:
        return "LONG"
    if s in {"SELL", "BEAR", "BEARISH", "DOWN", "SHORT", "MASTER_SHORT"}:
        return "SHORT"
    return "FLAT"


def resolve_effective_trend_context(
    *,
    router_regime: str,
    btc_bias: str,
    portfolio_engine: str = "",
    portfolio_direction: str = "",
    permission_engine: str = "",
    permission_direction: str = "",
    permission_gate: str = "",
) -> tuple[str, str]:
    """Bridge an authorized portfolio trend into the continuation FSM.

    The portfolio/orthogonal layer is the enforced world selector.  Requiring
    the older per-symbol router to independently say STRONG_* left eligible
    TREND symbols permanently idle.  We only bridge when the symbol's current
    permission explicitly authorizes the same TREND direction with a PASS
    gate.  A slow portfolio direction may also replace a transient FLAT BTC
    observer value; an opposite BTC value remains a veto.
    """
    reg = _norm_regime(router_regime)
    bias = _norm_bias(btc_bias)
    pdir = _norm_bias(portfolio_direction)
    allowed_dir = _norm_bias(permission_direction)
    gate = str(permission_gate or "").upper().strip()
    authorized = (
        str(portfolio_engine or "").upper().strip() == "TREND"
        and str(permission_engine or "").upper().strip() == "TREND"
        and gate in {"PASS", "PROBE_ONLY"}
        and pdir in {"LONG", "SHORT"}
        and allowed_dir == pdir
    )
    if not authorized:
        return reg, bias
    reg = "STRONG_UP" if pdir == "LONG" else "STRONG_DOWN"
    if bias == "FLAT":
        bias = pdir
    return reg, bias


STAGE_IDLE = "IDLE"
STAGE_BREAKOUT = "BREAKOUT"
STAGE_PULLBACK = "PULLBACK"
STAGE_FIRED = "FIRED"


@dataclass
class TrendContState:
    stage: str = STAGE_IDLE
    side: str = ""
    regime: str = ""
    breakout_price: float = 0.0
    breakout_bar: int = -1
    pullback_extreme: float = 0.0
    pullback_bar: int = -1
    episode_id: str = ""
    last_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TrendContSignal:
    side: str
    entry_price: float
    stop_loss: float
    confidence: float
    reason: str
    stage: str = "CONTINUATION"
    breakout_price: float = 0.0
    pullback_extreme: float = 0.0
    episode_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class TrendContinuationEngine:
    """Per-symbol state machine. One STRONG residency → at most one entry."""

    def __init__(self) -> None:
        self.state = TrendContState()
        self._cooldown_until_bar = -1
        self._spent_residency = False
        self._residency_key = ""

    def reset(self, *, reason: str = "reset") -> None:
        self.state = TrendContState(last_reason=reason)

    def release_unfilled(self, *, reason: str = "omega_reject") -> None:
        """Omega/quality rejected the fire: do not burn the STRONG residency."""
        self._spent_residency = False
        if self.state.stage == STAGE_FIRED:
            self.state.stage = STAGE_PULLBACK
            self.state.last_reason = reason

    def on_bar(
        self,
        *,
        regime: str,
        bar_idx: int,
        open_: float,
        high: float,
        low: float,
        close: float,
        ema50: float,
        ema200: float,
        atr: float,
        vol_ratio: float = 1.0,
        htf_ema20: float = 0.0,
        htf_ema50: float = 0.0,
        htf_atr: float = 0.0,
        btc_bias: str = "",
        symbol: str = "",
        seed: bool = False,
    ) -> tuple[TrendContState, TrendContSignal | None]:
        _ = open_
        reg = _norm_regime(regime)
        px = _safe(close)
        hi = _safe(high)
        lo = _safe(low)
        e50_3m = _safe(ema50)
        e200_3m = _safe(ema200)
        atr_3m = _safe(atr)
        vol = _safe(vol_ratio, 1.0)
        e20 = _safe(htf_ema20)
        e50 = _safe(htf_ema50) or e20
        atr_v = _safe(htf_atr)
        # 4H scale required for a real trigger; 3m ATR/EMA is noise.
        htf_ok = e20 > 0 and atr_v > 0
        if not htf_ok:
            e20 = e50_3m
            e50 = e50_3m
            atr_v = atr_3m
        bo_atr = max(0.05, _env_float("V5_TREND_BO_ATR", 0.25))
        pb_atr = max(0.05, _env_float("V5_TREND_PB_ATR", 0.40))
        cont_atr = max(0.05, _env_float("V5_TREND_CONT_ATR", 0.35))
        min_vol = _env_float("V5_TREND_MIN_VOL_RATIO", 0.9)
        max_pb_bars = int(_env_float("V5_TREND_MAX_PB_BARS", 160))

        if reg not in {"STRONG_UP", "STRONG_DOWN"} or px <= 0 or e20 <= 0 or atr_v <= 0:
            if self.state.stage != STAGE_IDLE:
                self.reset(reason=f"regime_exit:{reg or 'NONE'}")
            self._spent_residency = False
            self._residency_key = ""
            return self.state, None

        if not htf_ok:
            self.state.last_reason = "wait_htf"
            return self.state, None

        if self._residency_key and self._residency_key != reg:
            self._spent_residency = False
            self.reset(reason=f"residency_flip:{self._residency_key}->{reg}")
        self._residency_key = reg

        if self._spent_residency:
            self.state.last_reason = "spent_residency"
            return self.state, None

        side = "LONG" if reg == "STRONG_UP" else "SHORT"
        if self.state.side and self.state.side != side:
            self.reset(reason=f"side_flip:{self.state.side}->{side}")

        coin = str(symbol or "").upper().replace("USDT", "")
        # Seed from live history must track structure even while BTC is still
        # FLAT; live bars keep the alignment veto (or portfolio bridge).
        if (not seed) and coin and coin != "BTC":
            bb = _norm_bias(btc_bias)
            if side == "LONG" and bb != "LONG":
                self.state.last_reason = f"btc_not_aligned:{bb or 'FLAT'}"
                return self.state, None
            if side == "SHORT" and bb != "SHORT":
                self.state.last_reason = f"btc_not_aligned:{bb or 'FLAT'}"
                return self.state, None

        # ── IDLE → BREAKOUT (observe 4H-scale thrust; do not enter) ──
        if self.state.stage == STAGE_IDLE:
            if vol < min_vol:
                self.state.last_reason = f"wait_vol:{vol:.2f}"
                return self.state, None
            if side == "LONG":
                thrust = px >= e20 + bo_atr * atr_v and (e50 <= 0 or px > e50)
            else:
                thrust = px <= e20 - bo_atr * atr_v and (e50 <= 0 or px < e50)
            if thrust:
                eid = f"{side}_{int(bar_idx)}_{int(time.time())}"
                self.state = TrendContState(
                    stage=STAGE_BREAKOUT,
                    side=side,
                    regime=reg,
                    breakout_price=px,
                    breakout_bar=int(bar_idx),
                    pullback_extreme=lo if side == "LONG" else hi,
                    episode_id=eid,
                    last_reason=f"breakout_watch px={px:.6f}",
                )
            else:
                self.state.last_reason = "wait_breakout"
            return self.state, None

        # Invalidate if 4H structure breaks (EMA50 4H + buffer)
        guard = e50 if e50 > 0 else e20
        if side == "LONG" and lo < guard - 0.75 * atr_v:
            self.reset(reason="invalidate_below_htf_ema")
            return self.state, None
        if side == "SHORT" and hi > guard + 0.75 * atr_v:
            self.reset(reason="invalidate_above_htf_ema")
            return self.state, None

        # ── BREAKOUT → PULLBACK (touch 4H EMA20/50 or 4H ATR pullback) ──
        if self.state.stage == STAGE_BREAKOUT:
            if side == "LONG":
                pulled = lo <= self.state.breakout_price - pb_atr * atr_v or lo <= e20 or (e50 > 0 and lo <= e50)
            else:
                pulled = hi >= self.state.breakout_price + pb_atr * atr_v or hi >= e20 or (e50 > 0 and hi >= e50)
            if pulled:
                self.state.stage = STAGE_PULLBACK
                self.state.pullback_bar = int(bar_idx)
                self.state.pullback_extreme = lo if side == "LONG" else hi
                self.state.last_reason = f"pullback_start ext={self.state.pullback_extreme:.6f}"
            else:
                if side == "LONG" and px > self.state.breakout_price:
                    self.state.breakout_price = px
                if side == "SHORT" and px < self.state.breakout_price:
                    self.state.breakout_price = px
                late_bars = int(_env_float("V5_TREND_LATE_BARS", 0))
                held = int(bar_idx) - int(self.state.breakout_bar) if self.state.breakout_bar >= 0 else 0
                # One-sided melt-up may never touch 4H EMA. After one 4H of thrust, enter.
                if late_bars > 0 and held >= late_bars:
                    late_ready = (
                        (side == "LONG" and px >= e20)
                        or (side == "SHORT" and px <= e20)
                    )
                    if seed and late_ready:
                        self.state.last_reason = "seed_late_ready"
                        return self.state, None
                    if side == "LONG" and px >= e20:
                        stop = e20 - 0.35 * atr_v
                        conf = min(1.0, 0.40 + min(0.4, atr_v / max(px, 1e-9) * 20.0))
                        sig = TrendContSignal(
                            side=side,
                            entry_price=px,
                            stop_loss=round(stop, 8),
                            confidence=round(conf, 3),
                            reason=f"CONTINUATION_{side}_late_hold={held}_px={px:.6f}",
                            breakout_price=self.state.breakout_price,
                            pullback_extreme=self.state.pullback_extreme,
                            episode_id=self.state.episode_id,
                        )
                        self._spent_residency = True
                        self.state = TrendContState(
                            stage=STAGE_FIRED,
                            side=side,
                            regime=reg,
                            breakout_price=self.state.breakout_price,
                            breakout_bar=self.state.breakout_bar,
                            pullback_extreme=self.state.pullback_extreme,
                            pullback_bar=self.state.pullback_bar,
                            last_reason="spent_residency",
                            episode_id=self.state.episode_id,
                        )
                        return self.state, sig
                    if side == "SHORT" and px <= e20:
                        stop = e20 + 0.35 * atr_v
                        conf = min(1.0, 0.40 + min(0.4, atr_v / max(px, 1e-9) * 20.0))
                        sig = TrendContSignal(
                            side=side,
                            entry_price=px,
                            stop_loss=round(stop, 8),
                            confidence=round(conf, 3),
                            reason=f"CONTINUATION_{side}_late_hold={held}_px={px:.6f}",
                            breakout_price=self.state.breakout_price,
                            pullback_extreme=self.state.pullback_extreme,
                            episode_id=self.state.episode_id,
                        )
                        self._spent_residency = True
                        self.state = TrendContState(
                            stage=STAGE_FIRED,
                            side=side,
                            regime=reg,
                            breakout_price=self.state.breakout_price,
                            breakout_bar=self.state.breakout_bar,
                            pullback_extreme=self.state.pullback_extreme,
                            pullback_bar=self.state.pullback_bar,
                            last_reason="spent_residency",
                            episode_id=self.state.episode_id,
                        )
                        return self.state, sig
                self.state.last_reason = "breakout_holding"
            return self.state, None

        # ── PULLBACK → CONTINUATION entry ──
        if self.state.stage == STAGE_PULLBACK:
            if self.state.pullback_bar >= 0 and (int(bar_idx) - int(self.state.pullback_bar)) > max_pb_bars:
                self.reset(reason="pullback_timeout")
                return self.state, None
            if side == "LONG":
                self.state.pullback_extreme = min(self.state.pullback_extreme or lo, lo)
                resumed = (
                    px >= self.state.pullback_extreme + cont_atr * atr_v
                    and px >= e20
                    and px >= self.state.breakout_price * 0.997
                )
                stop = min(self.state.pullback_extreme, e20) - 0.35 * atr_v
            else:
                self.state.pullback_extreme = max(self.state.pullback_extreme or hi, hi)
                resumed = (
                    px <= self.state.pullback_extreme - cont_atr * atr_v
                    and px <= e20
                    and px <= self.state.breakout_price * 1.003
                )
                stop = max(self.state.pullback_extreme, e20) + 0.35 * atr_v

            if resumed:
                if seed:
                    self.state.last_reason = "seed_ready"
                    return self.state, None
                conf = min(1.0, 0.45 + min(0.4, atr_v / max(px, 1e-9) * 20.0) + (0.15 if vol >= 1.0 else 0.0))
                sig = TrendContSignal(
                    side=side,
                    entry_price=px,
                    stop_loss=round(stop, 8),
                    confidence=round(conf, 3),
                    reason=(
                        f"CONTINUATION_{side}_bo={self.state.breakout_price:.6f}"
                        f"_pb={self.state.pullback_extreme:.6f}_px={px:.6f}"
                    ),
                    breakout_price=self.state.breakout_price,
                    pullback_extreme=self.state.pullback_extreme,
                    episode_id=self.state.episode_id,
                )
                fired_state = TrendContState(
                    stage=STAGE_FIRED,
                    side=side,
                    regime=reg,
                    breakout_price=self.state.breakout_price,
                    breakout_bar=self.state.breakout_bar,
                    pullback_extreme=self.state.pullback_extreme,
                    pullback_bar=self.state.pullback_bar,
                    episode_id=self.state.episode_id,
                    last_reason="continuation_fired",
                )
                self._spent_residency = True
                self.state = TrendContState(
                    stage=STAGE_FIRED,
                    side=side,
                    regime=reg,
                    breakout_price=fired_state.breakout_price,
                    breakout_bar=fired_state.breakout_bar,
                    pullback_extreme=fired_state.pullback_extreme,
                    pullback_bar=fired_state.pullback_bar,
                    last_reason="spent_residency",
                    episode_id=fired_state.episode_id,
                )
                return fired_state, sig

            self.state.last_reason = "wait_continuation"
            return self.state, None

        return self.state, None
