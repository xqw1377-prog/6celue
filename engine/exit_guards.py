"""Exit-side guards: BTC reversal, Ghost Guard confirm, live margin cap.

Pure functions so live trader and tests share the same rules.
"""

from __future__ import annotations

import os
from typing import Literal

GhostAction = Literal["none", "exit", "tighten"]


def _norm_side(x: str) -> str:
    s = str(x or "").upper().strip()
    if s in {"BUY", "LONG"}:
        return "LONG"
    if s in {"SELL", "SHORT"}:
        return "SHORT"
    return s


def active_btc_side(*, position: str = "", direction: str = "") -> str:
    """Prefer exchange BTC position; else market direction. FLAT/NONE → FLAT."""
    pos = _norm_side(position)
    if pos in {"LONG", "SHORT"}:
        return pos
    d = _norm_side(direction)
    if d in {"LONG", "SHORT"}:
        return d
    return "FLAT"


def is_explicit_opposite(pos_side: str, btc_side: str) -> bool:
    """True only when both sides are LONG/SHORT and they disagree.

    FLAT/NONE must not count as opposite — that previously marked every
    long as a BTC reversal whenever BTC had no position.
    """
    p = _norm_side(pos_side)
    b = _norm_side(btc_side)
    if p not in {"LONG", "SHORT"} or b not in {"LONG", "SHORT"}:
        return False
    return p != b


def ghost_guard_action(
    *,
    divergence_bars: int,
    confirm_bars: int,
    current_r: float,
    omega: float,
    exempt_omega: float = 1.5,
) -> GhostAction:
    """Ghost Guard after a confirmed BTC-vs-position divergence.

    Losers wait `confirm_bars` (default 3). Winners may tighten immediately.
    """
    if float(omega or 0.0) >= float(exempt_omega):
        return "none"
    r = float(current_r or 0.0)
    need = max(1, int(confirm_bars or 1))
    if r < 0:
        if int(divergence_bars or 0) >= need:
            return "exit"
        return "none"
    if r > 0:
        return "tighten"
    return "none"


def live_margin_loss_exit_ratio(default: float = 0.30) -> float:
    """Configured in-trade force-close cap as fraction of margin. 0 = disabled.

    This is the raw env value. Use ``effective_margin_exit_cap`` for the
    leverage-scaled cap actually applied in live.
    """
    raw = os.environ.get("V5_LIVE_MARGIN_LOSS_EXIT_PCT", str(default))
    try:
        v = float(raw or default)
    except (TypeError, ValueError):
        v = float(default)
    if v <= 0:
        return 0.0
    return min(v, 1.0)


def effective_margin_exit_cap(
    *,
    leverage: float,
    hard_cap: float = 0.6,
    default_ratio: float = 0.30,
) -> float:
    """Margin-loss exit cap that keeps the 8x-era price stop when leverage rises.

    30% of margin at 8x = 3.75% price. After dynamic leverage (20x/30x) the
    same 30% collapses to 1.5%/1.0% and noise-stops winners. Scale the cap
    with leverage / 8, then clamp to ``hard_cap`` (default 60%).
    """
    configured = live_margin_loss_exit_ratio(default_ratio)
    if configured <= 0:
        return 0.0
    try:
        ref = float(os.environ.get("V5_MARGIN_EXIT_REF_LEVERAGE", "8") or 8)
    except (TypeError, ValueError):
        ref = 8.0
    ref = max(ref, 1.0)
    lev = max(float(leverage or 0.0), 1.0)
    hc = max(0.0, min(float(hard_cap or 0.0), 1.0))
    if hc <= 0:
        hc = 1.0
    scaled = configured * (lev / ref)
    return min(hc, max(configured, scaled))


def ghost_guard_exempt_omega(default: float = 8.0) -> float:
    """Omega at/above this skips Ghost Guard. Must sit at/above open max.

    Historical default 1.5 is dead under V5_OPEN_MIN_OMEGA=2.0 — every
    gated live entry was exempt. Default 8 matches V5_OPEN_MAX_OMEGA.
    """
    raw = os.environ.get("V5_GHOST_GUARD_EXEMPT_OMEGA", str(default))
    try:
        v = float(raw or default)
    except (TypeError, ValueError):
        v = float(default)
    return max(0.0, v)


def ghost_guard_confirm_bars(default: int = 3) -> int:
    raw = os.environ.get("V5_GHOST_GUARD_CONFIRM_BARS", str(default))
    try:
        n = int(float(raw or default))
    except (TypeError, ValueError):
        n = int(default)
    return max(1, n)


def market_lean_side() -> str:
    """UP / DOWN / NONE. P0 directional/lean first, then BTC bias."""
    try:
        from engine.orthogonal.directional_guard import (
            GUARD_DOWN,
            GUARD_UP,
            last_directional_guard,
        )
        snap = last_directional_guard()
        st = str(getattr(snap, "guard_state", "") or "")
        if st == GUARD_DOWN:
            return "DOWN"
        if st == GUARD_UP:
            return "UP"
        lean = str(getattr(snap, "mr_lean", "") or "").upper()
        if lean in {"UP", "DOWN"}:
            return lean
    except Exception:
        pass
    try:
        from engine.alpha_override import BTCDirectionManager
        bias = str(BTCDirectionManager.get_trend_bias() or "").upper()
        if bias in {"BEARISH", "DOWN"}:
            return "DOWN"
        if bias in {"BULLISH", "UP"}:
            return "UP"
    except Exception:
        pass
    return "NONE"


def position_is_with_lean(side: str, *, lean: str = "") -> bool:
    """True when the lot is on the same side as the active market lean."""
    sd = _norm_side(side)
    ln = str(lean or market_lean_side() or "").upper()
    if ln in {"DOWN", "BEARISH"} and sd == "SHORT":
        return True
    if ln in {"UP", "BULLISH"} and sd == "LONG":
        return True
    return False


def btc_reversal_confirmed_against(side: str) -> bool:
    """Clear BTC reverse vs this lot: H1 ≥1% or 3m ≥0.5% with resonance + volume."""
    sd = _norm_side(side)
    if sd not in {"LONG", "SHORT"}:
        return False
    try:
        from engine.btc_reversal import REL_ADVERSE, BtcReversalManager, position_relation
        snap = BtcReversalManager.get().snapshot()
        st = str(getattr(snap, "state", "") or "")
        grade = str(getattr(snap, "rev_grade", "") or "").upper()
        if (
            st.startswith("CONFIRMED_")
            and grade in {"CLEAR", "STRONG"}
            and position_relation(sd, snap.direction) == REL_ADVERSE
        ):
            return True
    except Exception:
        pass
    try:
        from engine.btc_shock_reversal import (
            BtcShockReversalManager,
            position_relation as shock_relation,
            shock_is_clear_reversal,
            REL_ADVERSE,
        )
        snap = BtcShockReversalManager.get().snapshot()
        if (
            shock_is_clear_reversal(snap)
            and shock_relation(sd, getattr(snap, "shock_dir", "")) == REL_ADVERSE
        ):
            return True
    except Exception:
        pass
    return False


def hold_with_trend(side: str, *, lean: str = "") -> bool:
    """With-lean lots ride the hard stop. Discretionary early exits stay off.

    BTC CONFIRMED reverse against the lot is the only early-flat exception.
    """
    if not position_is_with_lean(side, lean=lean):
        return False
    if lean:
        return True
    return not btc_reversal_confirmed_against(side)


def stop_is_profit_lock(
    *,
    side: str,
    entry: float,
    stop: float,
    initial_stop: float = 0.0,
) -> bool:
    """True when SL has been walked onto the profit side of entry / original SL.

    Stage-0 trail does this at <0.5R. Hitting that lock is not the disaster stop.
    """
    sd = _norm_side(side)
    ep = float(entry or 0.0)
    sl = float(stop or 0.0)
    init = float(initial_stop or 0.0)
    if ep <= 0 or sl <= 0:
        return False
    if sd == "LONG":
        if sl > ep + 1e-12:
            return True
        return init > 0 and sl > init + 1e-12
    if sd == "SHORT":
        if sl < ep - 1e-12:
            return True
        return init > 0 and sl < init - 1e-12
    return False


def _env_int(name: str, default: int, *, min_v: int = 0) -> int:
    raw = os.environ.get(name, str(default))
    try:
        n = int(float(raw or default))
    except (TypeError, ValueError):
        n = int(default)
    return max(min_v, n)


def _env_float(name: str, default: float, *, min_v: float = 0.0) -> float:
    raw = os.environ.get(name, str(default))
    try:
        v = float(raw or default)
    except (TypeError, ValueError):
        v = float(default)
    return max(min_v, v)


def btc_reversal_min_hold_bars(default: int = 8) -> int:
    """Bars before BTC-reversal may reduce / tighten. Default 8 ≈ 24min on 3m."""
    return _env_int("V5_BTC_REVERSAL_MIN_HOLD_BARS", default, min_v=0)


def btc_reversal_force_exit_min_hold_bars(default: int = 20) -> int:
    """Bars before an underwater BTC-reversal may full flatten. Default 20 ≈ 60min."""
    return _env_int("V5_BTC_REVERSAL_FORCE_EXIT_MIN_HOLD_BARS", default, min_v=0)


def counter_trend_be_min_r(default: float = 0.3) -> float:
    """Min current_r before COUNTER_TREND may snap SL to entry."""
    return _env_float("V5_COUNTER_TREND_BE_MIN_R", default, min_v=0.0)


BtcReversalAction = Literal["none", "reduce_70", "reduce_50", "tighten_be", "full_close"]


def btc_reversal_action(
    *,
    hold_bars: int,
    current_r: float,
    min_hold_bars: int | None = None,
    force_exit_min_hold_bars: int | None = None,
) -> BtcReversalAction:
    """Classify BTC-reversal response. New / scratch lots must not flatten.

    hold < min_hold → none (no flatten, no SL yank).
    hold >= min_hold and in profit → existing 70/50/BE ladder.
    hold >= force_min and underwater → full close. Until then, none.
    """
    min_hold = (
        btc_reversal_min_hold_bars()
        if min_hold_bars is None
        else max(0, int(min_hold_bars))
    )
    force_min = (
        btc_reversal_force_exit_min_hold_bars()
        if force_exit_min_hold_bars is None
        else max(0, int(force_exit_min_hold_bars))
    )
    force_min = max(min_hold, force_min)
    hb = int(hold_bars or 0)
    r = float(current_r or 0.0)
    if hb < min_hold:
        return "none"
    if r > 1.0:
        return "reduce_70"
    if r > 0.5:
        return "reduce_50"
    if r > 0.0:
        return "tighten_be"
    if hb >= force_min:
        return "full_close"
    return "none"
