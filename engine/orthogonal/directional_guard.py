"""P0 DIRECTIONAL DEFENSE GUARD.

Not a trend detector. Does not grant TREND entry or high leverage.

DIRECTIONAL = already enough to stop reverse MR
            ≠ already enough for high-leverage trend opens

Clock: rolling 4H/8H MarketBreadth (not CN midnight). Tick once per BTC 3m.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
import uuid
from dataclasses import asdict, dataclass

from engine.orthogonal.constants import (
    COIN_DOWN,
    COIN_NONE,
    COIN_UNKNOWN,
    COIN_UP,
    env_float,
    env_int,
    env_truthy,
)
from engine.orthogonal.mr_premise import (
    classify_mr_premise,
    judge_impulse_engine,
    mr_permissions,
)

logger = logging.getLogger("engine.orthogonal.directional_guard")

GUARD_OFF = "OFF"
GUARD_UP = "DIRECTIONAL_UP"
GUARD_DOWN = "DIRECTIONAL_DOWN"
GUARD_STALE = "STALE"
GUARD_LOCK = "TRANSITION_LOCK"

CORE_SYMBOLS = ("ETHUSDT", "SOLUSDT", "BNBUSDT")
P0_VERSION = "p0-directional-defense-20260921"
TREND_PERMISSION_CONTRACT = "trend_permission/1.0"
_TREND_SOURCE_ALIASES = frozenset({
    "TREND",
    "FAST_PROBE",
    "FASTPROBE",
    "MAJOR_TREND",
    "TREND_ENGINE",
})
ALIGNED_MR_MODE = "P0_ALIGNED_MR"
_SHOCK_ACTIVE = frozenset({"WATCH", "CONFIRMED", "EXTREME"})
_REV_ACTIVE = ("CONFIRMING", "CONFIRMED")


def guard_enabled() -> bool:
    return env_truthy("V5_P0_DIRECTIONAL_GUARD", "1")


def aligned_mr_enabled() -> bool:
    """Fill the empty with-direction MR side while P0 blocks the reverse edge.

    Not a TREND grant. Default off; live start script pins it on.
    """
    return guard_enabled() and env_truthy("V5_P0_ALIGNED_MR", "0")


def off_edge_threshold(base: float) -> float:
    """Widen 4H edge only if explicitly enabled AND premise is VALID.

    VALID restores native 4H rails. It does not by itself prove that
    doubling the rail width is reasonable. Default: no widen.
    """
    try:
        thr = max(0.0, float(base or 0.0))
    except (TypeError, ValueError):
        thr = 0.0
    if thr <= 0.0 or not guard_enabled():
        return thr
    if not env_truthy("V5_P0_OFF_EDGE_ENABLE", "0"):
        return thr
    snap = last_directional_guard()
    if str(getattr(snap, "guard_state", "") or "") != GUARD_OFF:
        return thr
    if str(getattr(snap, "mr_premise", "") or "") != "VALID":
        return thr
    try:
        mult = float(env_float("V5_P0_OFF_EDGE_MULT", 1.0) or 1.0)
    except (TypeError, ValueError):
        mult = 1.0
    if mult <= 1.0:
        return thr
    cap = 0.012
    try:
        cap = max(thr, float(env_float("V5_P0_OFF_EDGE_CAP", 0.012) or 0.012))
    except (TypeError, ValueError):
        cap = 0.012
    return min(cap, thr * mult)


def aligned_mr_max() -> int:
    return max(1, env_int("V5_P0_ALIGNED_MR_MAX", 2))


def aligned_mr_size_mult() -> float:
    try:
        v = float(env_float("V5_P0_ALIGNED_MR_SIZE_MULT", 0.5))
    except (TypeError, ValueError):
        v = 0.5
    return min(1.0, max(0.12, v))


def event_is_aligned_mr(evt: object) -> bool:
    """True when the open source is aligned MR, even if entry_mode was relabeled."""
    if isinstance(evt, dict):
        marks = (
            evt.get("entry_source"),
            evt.get("sizing_source"),
            evt.get("entry_mode"),
        )
    else:
        marks = (
            getattr(evt, "entry_source", ""),
            getattr(evt, "sizing_source", ""),
            getattr(evt, "entry_mode", ""),
        )
    return any(str(mark or "").upper().strip() == ALIGNED_MR_MODE for mark in marks)


def apply_open_risk_once(base_risk_usd: float, evt: object) -> float:
    """Discount the configured risk unit once. Do not pass an already reduced ratio."""
    try:
        base = float(base_risk_usd or 0.0)
    except (TypeError, ValueError):
        base = 0.0
    if base <= 0:
        return 0.0
    return base * float(open_risk_multiplier(evt))


def open_risk_multiplier(evt: object) -> float:
    """Aligned and RS-fill discounts stack once. Ordinary MR stays at 1."""
    mult = aligned_mr_size_mult() if event_is_aligned_mr(evt) else 1.0
    if isinstance(evt, dict):
        rs_fill = bool(evt.get("rs_fill"))
    else:
        rs_fill = bool(getattr(evt, "rs_fill", False))
    if not rs_fill:
        return mult
    try:
        fill_mult = float(env_float("V5_RS_FILL_RISK_MULT", 0.5))
    except (TypeError, ValueError):
        fill_mult = 0.5
    return mult * min(1.0, max(0.0, fill_mult))


def aligned_mr_want(snap: GuardSnapshot | None = None) -> str:
    if not aligned_mr_enabled():
        return ""
    snap = snap or last_directional_guard()
    st = str(getattr(snap, "guard_state", "") or "")
    if st == GUARD_UP:
        return "LONG"
    if st == GUARD_DOWN:
        return "SHORT"
    # chop_4h keeps GUARD_OFF on an otherwise certain 24h/4h lean. The
    # with-lean MR side is still the empty side P0 should fill.
    lean = str(getattr(snap, "mr_lean", "") or "").upper()
    prem = str(getattr(snap, "mr_premise", "") or "").upper()
    if st == GUARD_OFF and prem in {"WEAK", "BROKEN"}:
        if lean == "UP":
            return "LONG"
        if lean == "DOWN":
            return "SHORT"
    return ""


def aligned_mr_pullback_ok(
    *,
    close: float,
    h4: float,
    l4: float,
    want: str,
    edge_thr: float,
) -> bool:
    """With-direction, but not on the 4H extreme that generates the blocked reverse."""
    try:
        px = float(close or 0.0)
        hm = float(h4 or 0.0)
        lm = float(l4 or 0.0)
        thr = max(0.0, float(edge_thr or 0.0))
    except (TypeError, ValueError):
        return False
    if px <= 0.0 or hm <= 0.0 or lm <= 0.0 or hm <= lm:
        return False
    side = str(want or "").upper()
    if side == "LONG":
        return px < hm * (1.0 - thr)
    if side == "SHORT":
        return px > lm * (1.0 + thr)
    return False


def _coin_state_for(coin: str) -> str:
    raw = str(coin or "").upper().strip()
    if not raw:
        return COIN_NONE
    sym = raw if raw.endswith("USDT") else f"{raw}USDT"
    try:
        from engine.orthogonal.runtime import get_runtime
        rt = get_runtime()
        m = (getattr(rt, "coins", {}) or {}).get(sym)
        if m is None:
            return COIN_NONE
        return str(getattr(getattr(m, "state", None), "state", "") or COIN_NONE)
    except Exception:
        return COIN_NONE


def try_aligned_mr_side(
    *,
    close: float,
    h4: float,
    l4: float,
    edge_thr: float,
    coin: str = "",
) -> str:
    """Return LONG/SHORT when P0 has a direction and price is not at the reverse 4H edge."""
    want = aligned_mr_want()
    if want not in {"LONG", "SHORT"}:
        return ""
    snap = last_directional_guard()
    prem = str(getattr(snap, "mr_premise", "") or "")
    lean = str(getattr(snap, "mr_lean", "") or "")
    if prem == "UNKNOWN":
        return ""
    # BROKEN means native range-MR is invalid. It does not invalidate the
    # explicitly separate with-direction pullback path when all witnesses lean
    # with the active directional guard.
    if prem == "BROKEN" and (
        (want == "LONG" and lean != "UP")
        or (want == "SHORT" and lean != "DOWN")
    ):
        return ""
    st = _coin_state_for(coin)
    if st == COIN_UNKNOWN:
        return ""
    if want == "LONG" and st == COIN_DOWN:
        return ""
    if want == "SHORT" and st == COIN_UP:
        return ""
    if not aligned_mr_pullback_ok(
        close=close, h4=h4, l4=l4, want=want, edge_thr=edge_thr,
    ):
        return ""
    return want


@dataclass(frozen=True)
class GuardEvidence:
    n_valid: int = 0
    n_up: int = 0
    n_down: int = 0
    n_neutral: int = 0
    median_ret: float = 0.0
    fresh: bool = True
    btc_trend: str = COIN_NONE
    core_up: int = 0
    core_down: int = 0
    core_known: int = 0
    shock_dir: str = ""
    shock_level: str = ""
    reversal_dir: str = ""
    reversal_state: str = ""
    btc_ret_4h: float = 0.0
    btc_ret_8h: float = 0.0
    btc_ret_18h: float = 0.0
    btc_ret_24h: float = 0.0
    btc_last: float = 0.0
    btc_low_24h: float = 0.0
    btc_high_24h: float = 0.0
    h1_major: str = "NONE"
    h1_small: str = "NONE"
    chop_4h: bool = False
    h1_break: str = "NONE"
    h1_vol_expand: bool = False
    h1_vol_ratio: float = 0.0
    h1_streak: int = 0
    h1_last_ret: float = 0.0
    h1_known: bool = False
    shock_event: str = ""
    shock_move_180s: float = 0.0
    shock_breadth: float = 0.0
    shock_vol_ratio: float = 0.0
    rev_vol_ratio: float = 0.0
    rev_breadth: float = 0.0
    reversal_disp_pct: float = 0.0


@dataclass(frozen=True)
class GuardSnapshot:
    market_direction: str = "NONE"
    valid_count: int = 0
    direction_ratio: float = 0.0
    median_return: float = 0.0
    guard_state: str = GUARD_STALE
    blocked_side: str = "BOTH"
    block_reason: str = "UNTICKED"
    grants_trend_entry: bool = False
    grants_high_leverage: bool = False
    persist_streak: int = 0
    btc_role: str = "UNTICKED"
    lock_reason: str = ""
    p0_version: str = P0_VERSION
    btc_extreme: float = 0.0
    btc_last: float = 0.0
    retrace: float = 0.0
    invalidated_side: str = ""
    h1_major: str = "NONE"
    h1_small: str = "NONE"
    chop_4h: bool = False
    h1_break: str = "NONE"
    h1_vol_expand: bool = False
    mr_premise: str = "UNKNOWN"
    mr_premise_reason: str = ""
    mr_long_permission: str = "DENY"
    mr_short_permission: str = "DENY"
    trend_long_permission: str = "DENY"
    trend_short_permission: str = "DENY"
    mr_lean: str = "NONE"
    mr_close_policy: str = "NONE"
    mr_witnesses: tuple[str, ...] = ()
    mr_windows: tuple[str, ...] = ()
    breadth_window: str = "BINANCE_TICKER_24H"
    btc_ret_4h: float = 0.0
    btc_ret_24h: float = 0.0
    rev_grade: str = "NONE"
    strong_side: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["first_screen"] = first_screen_payload(self)
        return d


def _empty_stale(reason: str, *, n_valid: int = 0) -> GuardSnapshot:
    return GuardSnapshot(
        market_direction="NONE",
        valid_count=int(n_valid),
        direction_ratio=0.0,
        median_return=0.0,
        guard_state=GUARD_STALE,
        blocked_side="BOTH",
        block_reason=str(reason or "STALE"),
        mr_premise="UNKNOWN",
        mr_premise_reason=str(reason or "STALE"),
        mr_long_permission="DENY",
        mr_short_permission="DENY",
        trend_long_permission="DENY",
        trend_short_permission="DENY",
    )


def _candidate(ev: GuardEvidence) -> tuple[str, float]:
    n = int(ev.n_valid or 0)
    if n <= 0:
        return "NONE", 0.0
    if ev.n_down >= ev.n_up:
        return "DOWN", float(ev.n_down) / float(n)
    return "UP", float(ev.n_up) / float(n)


def _btc_price_side(ev: GuardEvidence) -> str:
    """24h ticker forms the episode. 4h/8h only fill in if 24h is missing."""
    min_r = env_float("V5_P0_BTC_RET_MIN", 0.01)
    r24 = float(ev.btc_ret_24h or 0.0)
    if r24 <= -min_r:
        return "DOWN"
    if r24 >= min_r:
        return "UP"
    r4 = float(ev.btc_ret_4h or 0.0)
    r8 = float(ev.btc_ret_8h or 0.0)
    r18 = float(ev.btc_ret_18h or 0.0)
    if r4 <= -min_r or r8 <= -min_r or r18 <= -min_r:
        return "DOWN"
    if r4 >= min_r or r8 >= min_r or r18 >= min_r:
        return "UP"
    return "NONE"


def _btc_live_clock(ev: GuardEvidence) -> str:
    """Hourly persistence only if BTC itself has left the noise band.

    Narrow-range BTC (4h/8h/24h all inside V5_P0_BTC_RET_MIN) is chop, not a
    live UP clock. h1_small in that band is the bounce that 禁空'd alts tonight.
    """
    if _btc_price_side(ev) == "NONE":
        return "NONE"
    small = str(ev.h1_small or "NONE")
    if small in {"UP", "DOWN"}:
        return small
    major = str(ev.h1_major or "NONE")
    if major in {"UP", "DOWN"}:
        return major
    min_r = env_float("V5_P0_BTC_RET_MIN", 0.01)
    r4 = float(ev.btc_ret_4h or 0.0)
    r8 = float(ev.btc_ret_8h or 0.0)
    if r4 <= -min_r:
        return "DOWN"
    if r4 >= min_r:
        return "UP"
    if r8 <= -min_r:
        return "DOWN"
    if r8 >= min_r:
        return "UP"
    return "NONE"


def _h1_rev_ret_min() -> float:
    return env_float("V5_P0_H1_REV_RET", env_float("V5_P0_RETRACE_MIN", 0.01))


def _shock_clear_reversal(ev: GuardEvidence, held: str) -> bool:
    """3m ≥0.5% adverse move + same-side resonance + volume expansion."""
    shock = str(ev.shock_dir or "").upper()
    level = str(ev.shock_level or "").upper()
    if held not in {"UP", "DOWN"} or shock not in {"UP", "DOWN"}:
        return False
    if (held == "DOWN" and shock != "UP") or (held == "UP" and shock != "DOWN"):
        return False
    if level not in {"CONFIRMED", "EXTREME"}:
        return False
    evt = str(ev.shock_event or "").upper()
    if evt and "SHOCK_REVERSAL" not in evt:
        return False
    need_3m = env_float("V5_BTC_REV_SHARP_3M", 0.005)
    need_b = env_float("V5_BTC_REV_BREADTH", 0.60)
    need_v = env_float("V5_BTC_REV_VOL_EXPANSION", 1.30)
    if abs(float(ev.shock_move_180s or 0.0)) + 1e-12 < need_3m:
        return False
    if float(ev.shock_breadth or 0.0) + 1e-12 < need_b:
        return False
    if float(ev.shock_vol_ratio or 0.0) + 1e-12 < need_v:
        return False
    return True


def _invalidation_grade(
    held: str,
    *,
    ev: GuardEvidence,
    px: float,
    extreme: float,
) -> tuple[str, str]:
    """none/clear/strong and a reason. Both flatten and P0 trend use this."""
    if held not in {"UP", "DOWN"}:
        return "none", ""
    from engine.btc_reversal import _better_grade, grade_h1_move, grade_sharp_3m

    vol = max(float(ev.shock_vol_ratio or 0.0), float(getattr(ev, "rev_vol_ratio", 0.0) or 0.0))
    breadth = max(float(ev.shock_breadth or 0.0), float(getattr(ev, "rev_breadth", 0.0) or 0.0))
    best = "none"
    reason = ""
    h1_ret = float(ev.h1_last_ret or 0.0)
    against_h1 = (
        (held == "DOWN" and h1_ret > 0.0)
        or (held == "UP" and h1_ret < 0.0)
    )
    if against_h1:
        g = grade_h1_move(h1_ret, vol=vol, breadth=breadth)
        if g != "none":
            best, reason = g, (
                f"H1_REV_{g.upper()}({held},h1_ret={h1_ret:.4f},"
                f"break={str(ev.h1_break or 'NONE')},streak={int(ev.h1_streak or 0)},"
                f"vol={vol:.2f},breadth={breadth:.3f})"
            )
    retrace = _retrace_from_extreme(held, last=px, extreme=extreme)
    g2 = grade_h1_move(retrace, vol=vol, breadth=breadth)
    if g2 != "none" and _better_grade(g2, best) == g2:
        best, reason = g2, (
            f"RETRACE_{g2.upper()}({held},low_or_high={extreme:.2f},"
            f"px={px:.2f},ret={retrace:.4f},vol={vol:.2f},breadth={breadth:.3f})"
        )
    if _shock_clear_reversal(ev, held):
        g3 = grade_sharp_3m(
            ret_3m=float(ev.shock_move_180s or 0.0),
            vol=float(ev.shock_vol_ratio or 0.0),
            breadth=float(ev.shock_breadth or 0.0),
        )
        if g3 != "none" and _better_grade(g3, best) == g3:
            best, reason = g3, (
                f"SHOCK_3M_{g3.upper()}({held},move180={float(ev.shock_move_180s or 0.0):.4f},"
                f"breadth={float(ev.shock_breadth or 0.0):.3f},"
                f"vol={float(ev.shock_vol_ratio or 0.0):.2f})"
            )
    return best, reason


def _invalidation_reason(
    held: str,
    *,
    ev: GuardEvidence,
    px: float,
    extreme: float,
) -> str:
    """Trend change only on a clear reverse.

    Path A: BTC hourly reverse ≥1%. Strong only if ≥2% and resonance + volume.
    Path B: 3m ≥0.5% plus same-side resonance and volume. Strong if ≥1%.
    A 4h clock flip or a sub-1% bounce is not enough.
    """
    _g, reason = _invalidation_grade(held, ev=ev, px=px, extreme=extreme)
    return reason


def _retrace_from_extreme(held_side: str, *, last: float, extreme: float) -> float:
    """Bounce from the down-episode low, or drop from the up-episode high."""
    px = float(last or 0.0)
    ext = float(extreme or 0.0)
    if px <= 0.0 or ext <= 0.0:
        return 0.0
    if held_side == "DOWN":
        return px / ext - 1.0
    if held_side == "UP":
        return 1.0 - px / ext
    return 0.0


def _seed_extreme(held_side: str, *, last: float, low24: float, high24: float) -> float:
    """Episode extreme: live last plus Binance 24h low/high so a restart still sees 75560."""
    px = float(last or 0.0)
    if held_side == "DOWN":
        cands = [x for x in (px, float(low24 or 0.0)) if x > 0.0]
        return min(cands) if cands else 0.0
    if held_side == "UP":
        cands = [x for x in (px, float(high24 or 0.0)) if x > 0.0]
        return max(cands) if cands else 0.0
    return px if px > 0.0 else 0.0


def _btc_align_ok(ev: GuardEvidence, btc_px: str) -> bool:
    """BTC ±1% 24h plus 60% of the 24-coin book same-side on Binance 24h.

    Red is down, green is up. Tiny 24h red still counts. Does not grant TREND.
    """
    if btc_px not in {"UP", "DOWN"}:
        return False
    universe = max(1, env_int("V5_P0_BTC_ALIGN_UNIVERSE", 24))
    need = env_float("V5_P0_BTC_ALIGN_SHARE", 0.60)
    same = int(ev.n_up if btc_px == "UP" else ev.n_down)
    return (float(same) / float(universe)) >= need


def _btc_role(ev: GuardEvidence, side: str) -> str:
    px = _btc_price_side(ev)
    if px == "DOWN":
        if side == "DOWN":
            return "PRICE_SUPPORT"
        if side == "UP":
            return "STRONG_REVERSE_HOLD"
    if px == "UP":
        if side == "UP":
            return "PRICE_SUPPORT"
        if side == "DOWN":
            return "STRONG_REVERSE_HOLD"
    btc = str(ev.btc_trend or COIN_NONE).upper()
    if btc in {"", COIN_NONE, COIN_UNKNOWN, "FLAT"}:
        return "NEUTRAL_NO_VETO"
    if side == "DOWN" and btc == COIN_DOWN:
        return "SUPPORT"
    if side == "UP" and btc == COIN_UP:
        return "SUPPORT"
    if side == "DOWN" and btc == COIN_UP:
        return "STRONG_REVERSE_HOLD"
    if side == "UP" and btc == COIN_DOWN:
        return "STRONG_REVERSE_HOLD"
    return "NEUTRAL_NO_VETO"


def _core_opposes(ev: GuardEvidence, side: str) -> bool:
    if int(ev.core_known or 0) < 2:
        return False
    if side == "DOWN" and ev.core_up >= 2 and ev.core_up > ev.core_down:
        return True
    if side == "UP" and ev.core_down >= 2 and ev.core_down > ev.core_up:
        return True
    return False


def _shock_opposes(ev: GuardEvidence, held: str) -> bool:
    """WATCH / price-only shock must not change the held trend."""
    return _shock_clear_reversal(ev, held)


def _reversal_opposes(ev: GuardEvidence, held: str) -> bool:
    st = str(ev.reversal_state or "").upper()
    if not st.startswith("CONFIRMED_"):
        return False
    direction = str(ev.reversal_dir or "").upper()
    if direction not in {"UP", "DOWN"}:
        if "UP" in st:
            direction = "UP"
        elif "DOWN" in st:
            direction = "DOWN"
    return (held == "DOWN" and direction == "UP") or (held == "UP" and direction == "DOWN")


def _breadth_fast_reverse(ev: GuardEvidence, held: str, median_min: float) -> bool:
    side, _share = _candidate(ev)
    mid = float(ev.median_ret or 0.0)
    if held == "DOWN" and side == "UP" and mid >= float(median_min):
        return True
    if held == "UP" and side == "DOWN" and mid <= -float(median_min):
        return True
    return False


def fast_counter_reason(ev: GuardEvidence, held: str, *, median_min: float) -> str:
    """Live conflict events only. Does not change BTC_SHOCK or CLOSE_ALL.

    24h ticker / book / core pool are lag. They must not LOCK. Hourly clock
    dying falls through to OFF. Shock and named reversal still veto.
    """
    del median_min
    if held not in {"UP", "DOWN"}:
        return ""
    if _shock_opposes(ev, held):
        return "BTC_SHOCK_COUNTER"
    if _reversal_opposes(ev, held):
        return "BTC_REVERSAL_COUNTER"
    return ""


class DirectionalGuardManager:
    _instance: DirectionalGuardManager | None = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self._mu = threading.Lock()
        self._state = GUARD_STALE
        self._pending = "NONE"
        self._streak = 0
        self._ticked = False
        self._last_bar_ts = 0
        self._extreme_px = 0.0
        self._invalidated_side = ""
        self._episode_side = ""
        self._rev_grade = "NONE"
        self._strong_side = ""
        self._last = _empty_stale("UNTICKED")
        self._decision_seq = 0
        self._decision_produced_at = 0.0
        self._decision_data_ts_ms = 0
        self._run_id = uuid.uuid4().hex[:12]

    @classmethod
    def get(cls) -> DirectionalGuardManager:
        with cls._lock:
            if cls._instance is None:
                cls._instance = DirectionalGuardManager()
            return cls._instance

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls._instance = DirectionalGuardManager()

    def snapshot(self) -> GuardSnapshot:
        with self._mu:
            return self._last

    def decision_identity(self) -> dict[str, object]:
        """One published snapshot. The same field values at a later time get a new id."""
        published = self.read_published_decision()
        return {
            "guard_snapshot_id": published["guard_snapshot_id"],
            "decision_produced_at": published["decision_produced_at"],
            "decision_data_ts_ms": published["decision_data_ts_ms"],
            "run_id": published["run_id"],
        }

    def read_published_decision(self) -> dict[str, object]:
        """Guard content and its snapshot id from one lock hold."""
        with self._mu:
            snap = self._last
            seq = int(getattr(self, "_decision_seq", 0) or 0)
            run = str(getattr(self, "_run_id", "") or "")
            return {
                "snapshot": snap,
                "run_id": run,
                "guard_snapshot_id": f"{run}-dg-{seq}" if seq > 0 and run else "unknown",
                "decision_produced_at": float(getattr(self, "_decision_produced_at", 0.0) or 0.0),
                "decision_data_ts_ms": int(getattr(self, "_decision_data_ts_ms", 0) or 0),
                "guard_state": str(getattr(snap, "guard_state", "") or ""),
                "block_reason": str(getattr(snap, "block_reason", "") or ""),
                "blocked_side": str(getattr(snap, "blocked_side", "") or ""),
                "mr_lean": str(getattr(snap, "mr_lean", "") or ""),
                "market_direction": str(getattr(snap, "market_direction", "") or ""),
            }

    def _publish_decision(self, *, data_ts_ms: int = 0) -> None:
        self._decision_seq = int(getattr(self, "_decision_seq", 0) or 0) + 1
        self._decision_produced_at = time.time()
        if int(data_ts_ms or 0) > 0:
            self._decision_data_ts_ms = int(data_ts_ms)

    def replace_snapshot(self, snap: GuardSnapshot) -> None:
        with self._mu:
            self._publish_decision(data_ts_ms=int(getattr(self, "_last_bar_ts", 0) or 0))
            self._last = snap
            self._state = str(snap.guard_state or GUARD_STALE)
            self._extreme_px = float(getattr(snap, "btc_extreme", 0.0) or 0.0)
            self._invalidated_side = str(getattr(snap, "invalidated_side", "") or "")
            self._rev_grade = str(getattr(snap, "rev_grade", "NONE") or "NONE")
            self._strong_side = str(getattr(snap, "strong_side", "") or "")
            st = str(snap.guard_state or "")
            if st == GUARD_UP:
                self._episode_side = "UP"
            elif st == GUARD_DOWN:
                self._episode_side = "DOWN"

    def note_window(
        self,
        ev: GuardEvidence,
        *,
        bar_ts_ms: int = 0,
        ohlcv_3m: list[tuple[int, float, float, float, float, float]] | None = None,
    ) -> GuardSnapshot:
        min_valid = max(1, env_int("V5_P0_GUARD_MIN_VALID", 16))
        on_share = env_float("V5_P0_GUARD_ON_SHARE", 0.70)
        on_need = max(1, env_int("V5_P0_GUARD_ON_WINDOWS", 2))
        off_need = max(1, env_int("V5_P0_GUARD_OFF_WINDOWS", 2))
        median_min = env_float("V5_P0_GUARD_MEDIAN_MIN", 0.004)

        with self._mu:
            ts = int(bar_ts_ms or 0)
            if ts > 0 and ts == self._last_bar_ts:
                return self._last
            if ts > 0:
                self._last_bar_ts = ts
            prev = self._state
            self._ticked = True
            if not ev.fresh or int(ev.n_valid or 0) < min_valid:
                self._state = GUARD_STALE
                self._pending = "NONE"
                self._streak = 0
                snap = _empty_stale(
                    f"STALE_FAIL_CLOSED(valid={int(ev.n_valid or 0)}<{min_valid},fresh={bool(ev.fresh)})",
                    n_valid=int(ev.n_valid or 0),
                )
                self._last = snap
                self._publish_decision(data_ts_ms=ts)
                if prev != GUARD_STALE:
                    logger.info(
                        "P0Guard state=%s valid_count=%s direction_ratio=%.3f median_return=%.5f "
                        "blocked_side=%s block_reason=%s",
                        snap.guard_state, snap.valid_count, snap.direction_ratio,
                        snap.median_return, snap.blocked_side, snap.block_reason,
                    )
                return snap

            side, share = _candidate(ev)
            mid = float(ev.median_ret or 0.0)
            mid_ok = (
                (side == "DOWN" and mid <= -median_min)
                or (side == "UP" and mid >= median_min)
            )
            book_committed = (
                side in {"UP", "DOWN"}
                and (share >= on_share)
                and mid_ok
            )
            btc_px = _btc_price_side(ev)
            arm_side = side
            if btc_px in {"UP", "DOWN"}:
                arm_side = btc_px
            btc_role = _btc_role(ev, arm_side if arm_side in {"UP", "DOWN"} else side)
            delay = btc_role == "STRONG_REVERSE_HOLD"
            if (not delay) and _core_opposes(ev, arm_side) and btc_px != arm_side:
                delay = True
            grind_share = env_float("V5_P0_GRIND_SHARE", 0.35)
            opp = int(ev.n_up if side == "DOWN" else ev.n_down)
            opp_cap = max(2, int(0.15 * max(1, int(ev.n_valid or 0))))
            grind_ok = (
                side in {"UP", "DOWN"}
                and mid_ok
                and not delay
                and share >= grind_share
                and opp <= opp_cap
            )
            btc_arm = (not delay) and _btc_align_ok(ev, btc_px)
            px = float(ev.btc_last or 0.0)
            episode = ""
            if self._state == GUARD_DOWN:
                episode = "DOWN"
            elif self._state == GUARD_UP:
                episode = "UP"
            elif self._state == GUARD_LOCK:
                episode = str(self._episode_side or "")
            if episode in {"UP", "DOWN"}:
                seeded = _seed_extreme(
                    episode,
                    last=px,
                    low24=float(ev.btc_low_24h or 0.0),
                    high24=float(ev.btc_high_24h or 0.0),
                )
                if seeded > 0:
                    if self._extreme_px <= 0:
                        self._extreme_px = seeded
                    elif episode == "DOWN":
                        self._extreme_px = min(self._extreme_px, seeded)
                    else:
                        self._extreme_px = max(self._extreme_px, seeded)
            if self._invalidated_side == "DOWN" and btc_px == "DOWN":
                if px > 0 and self._extreme_px > 0 and px < self._extreme_px:
                    self._invalidated_side = ""
                    self._extreme_px = px
                else:
                    btc_arm = False
            elif self._invalidated_side == "UP" and btc_px == "UP":
                if px > 0 and self._extreme_px > 0 and px > self._extreme_px:
                    self._invalidated_side = ""
                    self._extreme_px = px
                else:
                    btc_arm = False
            elif self._invalidated_side and btc_px in {"UP", "DOWN"} and btc_px != self._invalidated_side:
                self._invalidated_side = ""
            want = "NONE"
            h1_major = str(ev.h1_major or "NONE")
            h1_small = str(ev.h1_small or "NONE")
            h1_side = h1_major if h1_major in {"UP", "DOWN"} else h1_small
            # 3m chop only blocks the lagging 24h-all-red arm. Hourly *major*
            # still forms a direction. Hourly *small* is a bounce clock: it
            # must not arm against a one-sided 24h book (21/24 red + h1_small
            # UP was DIRECTIONAL_UP tonight).
            chop_blocks_lag = bool(ev.chop_4h) and h1_major not in {"UP", "DOWN"}
            if h1_major in {"UP", "DOWN"} and not delay:
                want = GUARD_UP if h1_major == "UP" else GUARD_DOWN
            elif (
                h1_small in {"UP", "DOWN"}
                and not delay
                and not (book_committed and side != h1_small)
            ):
                want = GUARD_UP if h1_small == "UP" else GUARD_DOWN
            elif btc_arm and not chop_blocks_lag:
                want = GUARD_UP if btc_px == "UP" else GUARD_DOWN
            elif (
                side in {"UP", "DOWN"}
                and (share >= on_share or grind_ok)
                and mid_ok
                and not delay
                and not bool(ev.chop_4h)
            ):
                want = GUARD_UP if side == "UP" else GUARD_DOWN
            if self._invalidated_side == "DOWN" and want == GUARD_DOWN:
                want = "NONE"
            elif self._invalidated_side == "UP" and want == GUARD_UP:
                want = "NONE"

            lock_reason = ""
            held_side = ""
            if self._state == GUARD_UP:
                held_side = "UP"
                self._episode_side = "UP"
            elif self._state == GUARD_DOWN:
                held_side = "DOWN"
                self._episode_side = "DOWN"
            elif self._state == GUARD_LOCK:
                held_side = str(self._episode_side or "")
            if held_side:
                lock_reason = fast_counter_reason(ev, held_side, median_min=median_min)

            retrace = _retrace_from_extreme(held_side, last=px, extreme=self._extreme_px)
            inv_grade, inv = _invalidation_grade(
                held_side, ev=ev, px=px, extreme=self._extreme_px,
            )
            if held_side and inv:
                still = False
                self._invalidated_side = held_side
                self._rev_grade = str(inv_grade or "clear").upper()
                if str(inv_grade) == "strong":
                    self._strong_side = "UP" if held_side == "DOWN" else "DOWN"
                lock_reason = inv
                if self._pending == GUARD_OFF:
                    self._streak += 1
                else:
                    self._pending = GUARD_OFF
                    self._streak = 1
                if self._streak >= off_need:
                    self._state = GUARD_OFF
            elif self._state in {GUARD_UP, GUARD_DOWN} and lock_reason:
                self._state = GUARD_LOCK
                self._pending = "NONE"
                self._streak = 0
            elif (
                self._state in {GUARD_UP, GUARD_DOWN}
                and book_committed
                and (
                    (self._state == GUARD_DOWN and side == "UP")
                    or (self._state == GUARD_UP and side == "DOWN")
                )
            ):
                # A confirmed cross-market reversal must be able to release a
                # stale directional episode even while the 4h clock says chop.
                # It only removes the old veto; it does not grant the opposite
                # direction or bypass the normal MR/TREND permission chain.
                if self._pending == GUARD_OFF:
                    self._streak += 1
                else:
                    self._pending = GUARD_OFF
                    self._streak = 1
                lock_reason = f"BREADTH_REVERSED_{side}"
                if self._streak >= off_need:
                    held = "DOWN" if self._state == GUARD_DOWN else "UP"
                    self._state = GUARD_OFF
                    self._invalidated_side = held
                    self._rev_grade = "CLEAR"
                    self._strong_side = ""
                    self._episode_side = ""
            elif self._state in {GUARD_UP, GUARD_DOWN}:
                # 4h clock / book color noise is not a trend change.
                self._pending = self._state
                self._streak = 0
                want = self._state
            elif self._state == GUARD_LOCK:
                if want in {GUARD_UP, GUARD_DOWN}:
                    if self._pending == want:
                        self._streak += 1
                    else:
                        self._pending = want
                        self._streak = 1
                    if self._streak >= on_need:
                        self._state = want
                        lock_reason = ""
                elif lock_reason in {"BTC_SHOCK_COUNTER", "BTC_REVERSAL_COUNTER"}:
                    self._pending = GUARD_LOCK
                    self._streak = 0
                    lock_reason = lock_reason or "TRANSITION_LOCK_WAIT"
                else:
                    # Hour clock gone: 24h all-red is lag, not a reason to keep BOTH blocked.
                    if self._pending == GUARD_OFF:
                        self._streak += 1
                    else:
                        self._pending = GUARD_OFF
                        self._streak = 1
                    if self._streak >= off_need:
                        self._state = GUARD_OFF
                        lock_reason = ""
            elif want in {GUARD_UP, GUARD_DOWN}:
                if self._pending == want:
                    self._streak += 1
                else:
                    self._pending = want
                    self._streak = 1
                if self._streak >= on_need:
                    self._state = want
            else:
                self._pending = "NONE"
                self._streak = 0
                if self._state == GUARD_STALE:
                    self._state = GUARD_OFF

            if prev != self._state and self._state in {GUARD_UP, GUARD_DOWN}:
                entering = "UP" if self._state == GUARD_UP else "DOWN"
                self._episode_side = entering
                # LOCK/STALE flicker must keep the episode low. Fresh episode only from OFF.
                if prev == GUARD_OFF:
                    seeded = _seed_extreme(
                        entering,
                        last=px,
                        low24=float(ev.btc_low_24h or 0.0),
                        high24=float(ev.btc_high_24h or 0.0),
                    )
                    if seeded > 0:
                        self._extreme_px = seeded
                    self._invalidated_side = ""
                elif self._extreme_px <= 0:
                    seeded = _seed_extreme(
                        entering,
                        last=px,
                        low24=float(ev.btc_low_24h or 0.0),
                        high24=float(ev.btc_high_24h or 0.0),
                    )
                    if seeded > 0:
                        self._extreme_px = seeded
            elif self._state == GUARD_OFF and not self._invalidated_side:
                self._extreme_px = 0.0
                self._episode_side = ""
            elif self._state == GUARD_OFF:
                self._episode_side = ""

            # Same-tick: only the two reverse bars unblock, not a 4h clock flip.
            if self._state in {GUARD_UP, GUARD_DOWN, GUARD_LOCK}:
                held = (
                    "UP" if self._state == GUARD_UP
                    else "DOWN" if self._state == GUARD_DOWN
                    else str(self._episode_side or "")
                )
                retrace = _retrace_from_extreme(held, last=px, extreme=self._extreme_px)
                inv_grade, inv = _invalidation_grade(held, ev=ev, px=px, extreme=self._extreme_px)
                if inv:
                    self._invalidated_side = held
                    self._rev_grade = str(inv_grade or "clear").upper()
                    if str(inv_grade) == "strong":
                        self._strong_side = "UP" if held == "DOWN" else "DOWN"
                    lock_reason = inv
                    self._state = GUARD_OFF
                    self._pending = GUARD_OFF
                    self._streak = off_need
                    self._episode_side = ""

            blocked = "NONE"
            reason = "OK"
            market = "NONE"
            if self._state == GUARD_LOCK:
                blocked = "BOTH"
                reason = f"TRANSITION_LOCK({lock_reason or 'WAIT'})"
            elif self._state == GUARD_DOWN:
                blocked = "LONG"
                reason = "DIRECTIONAL_DOWN_BLOCK_MR_LONG"
                market = "DOWN"
            elif self._state == GUARD_UP:
                blocked = "SHORT"
                reason = "DIRECTIONAL_UP_BLOCK_MR_SHORT"
                market = "UP"
            prem = classify_mr_premise(
                fresh=bool(ev.fresh),
                n_valid=int(ev.n_valid or 0),
                n_up=int(ev.n_up or 0),
                n_down=int(ev.n_down or 0),
                median_ret=float(ev.median_ret or 0.0),
                chop_4h=bool(ev.chop_4h),
                h1_major=str(ev.h1_major or "NONE"),
                h1_small=str(ev.h1_small or "NONE"),
                btc_ret_24h=float(ev.btc_ret_24h or 0.0),
                btc_ret_4h=float(ev.btc_ret_4h or 0.0),
                ohlcv_3m=ohlcv_3m,
            )
            mr_l, mr_s, tr_l, tr_s = mr_permissions(
                guard_state=self._state, premise=prem,
            )
            impulse = judge_impulse_engine(
                float(ev.btc_ret_24h or 0.0),
                ohlcv_3m=ohlcv_3m,
            )
            if self._state not in {GUARD_LOCK, GUARD_STALE}:
                if prem.status == "UNKNOWN":
                    blocked = "BOTH"
                    reason = prem.reason
                elif prem.status == "BROKEN":
                    reason = prem.reason
                    lean = str(prem.lean or "NONE")
                    if lean == "UP":
                        blocked = "BOTH" if self._state == GUARD_DOWN else "SHORT"
                    elif lean == "DOWN":
                        blocked = "BOTH" if self._state == GUARD_UP else "LONG"
                    else:
                        blocked = "BOTH"
                elif self._state == GUARD_OFF and prem.status == "WEAK":
                    reason = prem.reason
                    lean = str(prem.lean or "NONE")
                    if lean == "UP":
                        blocked = "SHORT"
                    elif lean == "DOWN":
                        blocked = "LONG"
            if impulse.mode and self._state not in {GUARD_LOCK, GUARD_STALE}:
                r24 = float(ev.btc_ret_24h or 0.0)
                r4 = float(ev.btc_ret_4h or 0.0)
                if impulse.mode == "NEW_TREND" and impulse.trend_side == "UP":
                    mr_l, mr_s, tr_l, tr_s = "ALLOW", "DENY", "ALLOW", "DENY"
                    blocked = "SHORT"
                    market = "UP"
                    self._state = GUARD_UP
                    reason = f"IMPULSE_NEW_TREND_UP(24h={r24:.4f},4h={r4:.4f})"
                elif impulse.mode == "NEW_TREND" and impulse.trend_side == "DOWN":
                    mr_l, mr_s, tr_l, tr_s = "DENY", "ALLOW", "DENY", "ALLOW"
                    blocked = "LONG"
                    market = "DOWN"
                    self._state = GUARD_DOWN
                    reason = f"IMPULSE_NEW_TREND_DOWN(24h={r24:.4f},4h={r4:.4f})"
                elif impulse.stalled_side == "DOWN":
                    # Old side stops. The reverse side keeps the permission it
                    # already had; this reason does not add one.
                    mr_s = "DENY"
                    tr_l, tr_s = "DENY", "DENY"
                    blocked = "SHORT" if str(mr_l).upper() == "ALLOW" else "BOTH"
                    market = "NONE"
                    reason = f"IMPULSE_4H_REVERSAL(stalled=DOWN,24h={r24:.4f},4h={r4:.4f})"
                elif impulse.stalled_side == "UP":
                    mr_l = "DENY"
                    tr_l, tr_s = "DENY", "DENY"
                    blocked = "LONG" if str(mr_s).upper() == "ALLOW" else "BOTH"
                    market = "NONE"
                    reason = f"IMPULSE_4H_REVERSAL(stalled=UP,24h={r24:.4f},4h={r4:.4f})"
            elif self._state not in {GUARD_LOCK, GUARD_STALE} and _book_is_4h_reversal():
                # The board already says 4H reversal (MR, no bias). A leftover
                # down/up lean must not keep advertising 偏空·空可开 / 偏多·多可开.
                lean = str(prem.lean or "NONE")
                r24 = float(ev.btc_ret_24h or 0.0)
                if lean == "DOWN" and str(mr_s).upper() == "ALLOW":
                    mr_l, mr_s, tr_l, tr_s = "ALLOW", "DENY", "DENY", "DENY"
                    blocked = "SHORT"
                    market = "NONE"
                    self._state = GUARD_OFF
                    reason = f"ENGINE_4H_REVERSAL(no_bias,stalled=DOWN,24h={r24:.4f})"
                elif lean == "UP" and str(mr_l).upper() == "ALLOW":
                    mr_l, mr_s, tr_l, tr_s = "DENY", "ALLOW", "DENY", "DENY"
                    blocked = "LONG"
                    market = "NONE"
                    self._state = GUARD_OFF
                    reason = f"ENGINE_4H_REVERSAL(no_bias,stalled=UP,24h={r24:.4f})"
            trend_side = _confirmed_trend_side()
            if (
                trend_side
                and not impulse.mode
                and self._state not in {GUARD_LOCK, GUARD_STALE}
            ):
                lean = str(prem.lean or "NONE")
                if (
                    trend_side == "DOWN"
                    and self._state != GUARD_UP
                    and (lean == "DOWN" or self._state == GUARD_DOWN)
                ):
                    tr_s = "ALLOW"
                elif (
                    trend_side == "UP"
                    and self._state != GUARD_DOWN
                    and (lean == "UP" or self._state == GUARD_UP)
                ):
                    tr_l = "ALLOW"
            snap = GuardSnapshot(
                market_direction=market,
                valid_count=int(ev.n_valid or 0),
                direction_ratio=round(share, 4),
                median_return=round(mid, 6),
                guard_state=self._state,
                blocked_side=blocked,
                block_reason=reason,
                grants_trend_entry=(
                    (
                        impulse.mode == "NEW_TREND"
                        and self._state not in {GUARD_LOCK, GUARD_STALE}
                    )
                    or (
                        str(self._rev_grade or "").upper() == "STRONG"
                        and str(self._strong_side or "") in {"UP", "DOWN"}
                        and not (
                            (self._state == GUARD_DOWN and self._strong_side == "UP")
                            or (self._state == GUARD_UP and self._strong_side == "DOWN")
                            or self._state in {GUARD_LOCK, GUARD_STALE}
                        )
                    )
                ),
                grants_high_leverage=False,
                persist_streak=int(self._streak or 0),
                btc_role=btc_role,
                lock_reason=str(lock_reason or ""),
                btc_extreme=round(float(self._extreme_px or 0.0), 4),
                btc_last=round(float(px or 0.0), 4),
                retrace=round(float(retrace or 0.0), 6),
                invalidated_side=str(self._invalidated_side or ""),
                h1_major=str(ev.h1_major or "NONE"),
                h1_small=str(ev.h1_small or "NONE"),
                chop_4h=bool(ev.chop_4h),
                h1_break=str(ev.h1_break or "NONE"),
                h1_vol_expand=bool(ev.h1_vol_expand),
                mr_premise=str(prem.status),
                mr_premise_reason=str(prem.reason or ""),
                mr_long_permission=mr_l,
                mr_short_permission=mr_s,
                trend_long_permission=tr_l,
                trend_short_permission=tr_s,
                mr_lean=str(prem.lean or "NONE"),
                mr_close_policy=str(prem.close_policy or "NONE"),
                mr_witnesses=tuple(prem.witnesses or ()),
                mr_windows=tuple(prem.windows or ()),
                breadth_window="BINANCE_TICKER_24H",
                btc_ret_4h=round(float(ev.btc_ret_4h or 0.0), 6),
                btc_ret_24h=round(float(ev.btc_ret_24h or 0.0), 6),
                rev_grade=str(self._rev_grade or "NONE").upper(),
                strong_side=str(self._strong_side or ""),
            )
            prev_prem = str(getattr(self._last, "mr_premise", "") or "")
            try:
                from engine.live.impulse_switch_pause import note_guard_snapshot
                note_guard_snapshot(self._last, snap)
            except Exception:
                pass
            self._last = snap
            self._publish_decision(data_ts_ms=ts)
            if prev != self._state or prev_prem != str(prem.status):
                logger.info(
                    "P0Guard market_direction=%s valid_count=%s direction_ratio=%.3f "
                    "median_return=%.5f guard_state=%s blocked_side=%s block_reason=%s "
                    "btc_role=%s lock_reason=%s btc_px=%s btc_ret_8h=%.4f btc_ret_18h=%.4f "
                    "btc_ret_24h=%.4f same_up=%s same_down=%s extreme=%.2f last=%.2f retrace=%.4f "
                    "h1_major=%s h1_small=%s chop=%s h1_break=%s vol_x=%.2f "
                    "mr_premise=%s mr_long=%s mr_short=%s trend_grant=%s",
                    snap.market_direction, snap.valid_count, snap.direction_ratio,
                    snap.median_return, snap.guard_state, snap.blocked_side, snap.block_reason,
                    snap.btc_role, snap.lock_reason, btc_px,
                    float(ev.btc_ret_8h or 0.0), float(ev.btc_ret_18h or 0.0),
                    float(ev.btc_ret_24h or 0.0), int(ev.n_up or 0), int(ev.n_down or 0),
                    float(self._extreme_px or 0.0), float(px or 0.0), float(retrace or 0.0),
                    str(ev.h1_major or "NONE"), str(ev.h1_small or "NONE"),
                    int(bool(ev.chop_4h)), str(ev.h1_break or "NONE"),
                    float(ev.h1_vol_ratio or 0.0),
                    snap.mr_premise, snap.mr_long_permission, snap.mr_short_permission,
                    int(bool(snap.grants_trend_entry)),
                )
            return snap


def evidence_from_runtime(rt: object) -> GuardEvidence:
    breadth = getattr(rt, "breadth", None)
    st = getattr(breadth, "state", None)
    n_valid = int(getattr(st, "n_votes", 0) or 0)
    n_up = int(getattr(st, "n_up", 0) or 0)
    n_down = int(getattr(st, "n_down", 0) or 0)
    n_neu = int(getattr(st, "n_neutral", 0) or 0)
    mid = float(getattr(st, "median_ret", 0.0) or 0.0)
    reason = str(getattr(st, "reason", "") or "")
    fresh = "insufficient" not in reason.lower() and n_valid > 0
    t24 = _ticker_24h_book(rt)
    if t24 is not None:
        n_valid, n_up, n_down, n_neu, mid = t24
        fresh = n_valid > 0
    btc_trend = COIN_NONE
    try:
        coins = getattr(rt, "coins", {}) or {}
        btc = coins.get("BTCUSDT")
        btc_trend = str(getattr(getattr(btc, "state", None), "state", "") or COIN_NONE)
    except Exception:
        btc_trend = COIN_NONE
    core_up = core_down = core_known = 0
    vote_of = getattr(breadth, "vote_of", None)
    if callable(vote_of):
        for sym in CORE_SYMBOLS:
            v = str(vote_of(sym) or "UNKNOWN").upper()
            if v == "UP":
                core_up += 1
                core_known += 1
            elif v == "DOWN":
                core_down += 1
                core_known += 1
            elif v == "NEUTRAL":
                core_known += 1
    shock_dir = shock_level = shock_event = reversal_dir = reversal_state = ""
    shock_move_180s = shock_breadth = shock_vol_ratio = 0.0
    rev_vol_ratio = rev_breadth = rev_disp_pct = 0.0
    try:
        from engine.btc_shock_reversal import BtcShockReversalManager
        sh = BtcShockReversalManager.get().snapshot()
        shock_dir = str(getattr(sh, "shock_dir", "") or "")
        shock_level = str(getattr(sh, "level", "") or "")
        shock_event = str(getattr(sh, "event", "") or "")
        shock_move_180s = float(getattr(sh, "move_180s", 0.0) or 0.0)
        shock_breadth = float(getattr(sh, "breadth", 0.0) or 0.0)
        shock_vol_ratio = float(getattr(sh, "volume_ratio", 0.0) or 0.0)
    except Exception:
        shock_dir = shock_level = shock_event = ""
    try:
        from engine.btc_reversal import BtcReversalManager
        rv = BtcReversalManager.get().snapshot()
        reversal_dir = str(getattr(rv, "direction", "") or "")
        reversal_state = str(getattr(rv, "state", "") or "")
        rev_vol_ratio = float(getattr(rv, "vol_ratio", 0.0) or 0.0)
        rev_breadth = float(getattr(rv, "breadth", 0.0) or 0.0)
        rev_disp_pct = float(getattr(rv, "disp_mag", 0.0) or 0.0)
    except Exception:
        reversal_dir = reversal_state = ""
        rev_disp_pct = 0.0
    r4, r8, r18, r24 = _btc_rets_from_runtime(rt)
    h1 = None
    try:
        from engine.orthogonal.btc_h1_clock import snapshot_from_observer
        h1 = snapshot_from_observer()
    except Exception:
        h1 = None
    return GuardEvidence(
        n_valid=n_valid,
        n_up=n_up,
        n_down=n_down,
        n_neutral=n_neu,
        median_ret=mid,
        fresh=fresh,
        btc_trend=btc_trend,
        core_up=core_up,
        core_down=core_down,
        core_known=core_known,
        shock_dir=shock_dir,
        shock_level=shock_level,
        shock_event=shock_event,
        shock_move_180s=shock_move_180s,
        shock_breadth=shock_breadth,
        shock_vol_ratio=shock_vol_ratio,
        reversal_dir=reversal_dir,
        reversal_state=reversal_state,
        reversal_disp_pct=rev_disp_pct,
        rev_vol_ratio=rev_vol_ratio,
        rev_breadth=rev_breadth,
        btc_ret_4h=r4,
        btc_ret_8h=r8,
        btc_ret_18h=r18,
        btc_ret_24h=r24,
        btc_last=float(getattr(rt, "btc_last_px", 0.0) or 0.0),
        btc_low_24h=float(getattr(rt, "btc_low_24h", 0.0) or 0.0),
        btc_high_24h=float(getattr(rt, "btc_high_24h", 0.0) or 0.0),
        h1_major=str(getattr(h1, "major", "NONE") or "NONE"),
        h1_small=str(getattr(h1, "small", "NONE") or "NONE"),
        chop_4h=bool(getattr(h1, "chop_4h", False)),
        h1_break=str(getattr(h1, "break_24h", "NONE") or "NONE"),
        h1_vol_expand=bool(getattr(h1, "vol_expand", False)),
        h1_vol_ratio=float(getattr(h1, "vol_ratio", 0.0) or 0.0),
        h1_streak=int(getattr(h1, "h1_streak", 0) or 0),
        h1_last_ret=float(getattr(h1, "last_ret", 0.0) or 0.0),
        h1_known=int(getattr(h1, "n_h1", 0) or 0) >= 2,
    )


def _ticker_24h_book(rt: object) -> tuple[int, int, int, int, float] | None:
    """Binance 24h red/green for the 24-coin book, including BTC.

    Any negative percent is down. No 4h/8h deadzone.
    """
    pcts = getattr(rt, "ticker_24h_pct", None) or {}
    if not isinstance(pcts, dict) or len(pcts) < 8:
        return None
    n_up = n_down = n_neu = 0
    rets: list[float] = []
    for raw in pcts.values():
        try:
            r = float(raw or 0.0)
        except (TypeError, ValueError):
            continue
        rets.append(r)
        if r < 0:
            n_down += 1
        elif r > 0:
            n_up += 1
        else:
            n_neu += 1
    n = n_up + n_down + n_neu
    if n < 8:
        return None
    mid = 0.0
    if rets:
        ys = sorted(rets)
        mid = ys[len(ys) // 2]
    return n, n_up, n_down, n_neu, mid


def _roll_ret(xs: list[float], bars: int) -> float:
    if len(xs) <= bars:
        return 0.0
    a = float(xs[-(bars + 1)] or 0.0)
    b = float(xs[-1] or 0.0)
    if a <= 0.0 or b <= 0.0:
        return 0.0
    return b / a - 1.0


def _ret_18h_from_observer() -> float:
    try:
        from engine.live.btc_observer import recent_closes
        return _roll_ret(recent_closes(400), 360)
    except Exception:
        return 0.0


def _roll_4h8h_from_observer() -> tuple[float, float]:
    """80×3m = 4h, 160×3m = 8h. Live clock for slow reversal, not the 24h lag."""
    try:
        from engine.live.btc_observer import recent_closes
        xs = recent_closes(200)
        return _roll_ret(xs, 80), _roll_ret(xs, 160)
    except Exception:
        return 0.0, 0.0


def _btc_rets_from_runtime(rt: object) -> tuple[float, float, float, float]:
    r4 = float(getattr(rt, "btc_ret_4h", 0.0) or 0.0)
    r8 = float(getattr(rt, "btc_ret_8h", 0.0) or 0.0)
    r18 = float(getattr(rt, "btc_ret_18h", 0.0) or 0.0)
    r24 = float(getattr(rt, "btc_ret_24h", 0.0) or 0.0)
    pcts = getattr(rt, "ticker_24h_pct", None) or {}
    if isinstance(pcts, dict) and "BTCUSDT" in pcts:
        try:
            r24 = float(pcts.get("BTCUSDT") or 0.0)
        except (TypeError, ValueError):
            pass
    roll4, r8_roll = _roll_4h8h_from_observer()
    if roll4:
        r4 = roll4
    if r8_roll:
        r8 = r8_roll
    if not (r4 or r8 or r18 or r24):
        try:
            from engine.live.btc_observer import snapshot as btc_obs_snap
            snap = btc_obs_snap()
            r4 = float(getattr(snap, "ret_4h", 0.0) or 0.0)
            r8 = float(getattr(snap, "ret_8h", 0.0) or 0.0)
            if not r24:
                r24 = float(getattr(snap, "ret_24h", 0.0) or 0.0)
        except Exception:
            pass
    if not r18:
        r18 = _ret_18h_from_observer()
    return r4, r8, r18, r24


def tick_from_runtime(rt: object, *, bar_ts_ms: int = 0) -> GuardSnapshot:
    rows: list[tuple[int, float, float, float, float, float]] = []
    try:
        from engine.live.btc_observer import recent_ohlcv
        rows = recent_ohlcv(200)
    except Exception:
        rows = []
    return DirectionalGuardManager.get().note_window(
        evidence_from_runtime(rt),
        bar_ts_ms=int(bar_ts_ms or 0),
        ohlcv_3m=rows,
    )


def last_directional_guard() -> GuardSnapshot:
    return DirectionalGuardManager.get().snapshot()


def _book_is_4h_reversal() -> bool:
    """MR with no directional bias is the 4H-reversal book on the header."""
    try:
        from engine.orthogonal.runtime import last_portfolio_decision

        dec = last_portfolio_decision()
    except Exception:
        return False
    if dec is None:
        return False
    eng = str(getattr(dec, "portfolio_engine", "") or "").upper()
    bias = str(getattr(dec, "directional_bias", "") or "").upper()
    if eng != "MR":
        return False
    if bias.endswith("_UP") or bias.endswith("_DOWN"):
        return False
    return True


def _confirmed_trend_side() -> str:
    """UP/DOWN only when the portfolio runs TREND on a CLEAR/STRONG bias.

    WEAK (震荡偏多/偏空) is MR and never grants TREND here.
    """
    try:
        from engine.orthogonal.runtime import last_portfolio_decision

        dec = last_portfolio_decision()
    except Exception:
        return ""
    if dec is None:
        return ""
    if str(getattr(dec, "portfolio_engine", "") or "").upper() != "TREND":
        return ""
    bias = str(getattr(dec, "directional_bias", "") or "").upper()
    if bias in {"CLEAR_UP", "STRONG_UP"}:
        return "UP"
    if bias in {"CLEAR_DOWN", "STRONG_DOWN"}:
        return "DOWN"
    return ""


def live_open_bias_side() -> str:
    """Side new MR opens must follow once the portfolio bias has turned.

    WEAK_UP / WEAK_DOWN apply on the first 4H bar. Empty means the 24h lean
    still owns the gate. This does not grant TREND and does not flatten.
    """
    raw = ""
    try:
        from engine.orthogonal.runtime import last_portfolio_decision

        dec = last_portfolio_decision()
        raw = str(getattr(dec, "directional_bias", "") or "")
    except Exception:
        raw = ""
    b = str(raw or "").upper()
    if b == "UP" or b.endswith("_UP"):
        return "UP"
    if b == "DOWN" or b.endswith("_DOWN"):
        return "DOWN"
    return ""


def counter_to_lean_side(snap: GuardSnapshot | None = None) -> str:
    """The side that fights P0 lean / DIRECTIONAL. Empty when the book has no lean."""
    snap = snap or last_directional_guard()
    lean = str(getattr(snap, "mr_lean", "") or "").upper()
    st = str(getattr(snap, "guard_state", "") or "")
    if lean == "DOWN":
        return "LONG"
    if lean == "UP":
        return "SHORT"
    if st == GUARD_DOWN:
        return "LONG"
    if st == GUARD_UP:
        return "SHORT"
    return ""


def is_trend_open_source(engine_source: str = "", entry_mode: str = "") -> bool:
    """FAST_PROBE is a TREND origin. It must not use the MR permission rail."""
    src = str(engine_source or "").upper().strip().replace("-", "_")
    mode = str(entry_mode or "").upper().strip().replace("-", "_")
    return src in _TREND_SOURCE_ALIASES or mode in _TREND_SOURCE_ALIASES or mode == "FAST_PROBE"


def _norm_trend_perm(raw: str) -> str:
    v = str(raw or "").upper().strip()
    if v in {"ALLOW", "DENY"}:
        return v
    if v in {"", "NONE", "UNKNOWN", "MISSING", "STALE"}:
        return "MISSING"
    return v


def trend_directional_permission(snap: GuardSnapshot, side: str) -> str:
    """Unique directional TREND permission. This field is the authority."""
    sd = str(side or "").upper().strip()
    if sd in {"BUY"}:
        sd = "LONG"
    if sd in {"SELL"}:
        sd = "SHORT"
    raw = snap.trend_short_permission if sd == "SHORT" else snap.trend_long_permission
    return _norm_trend_perm(raw)


def _permission_snapshot_id(snap: GuardSnapshot) -> str:
    blob = "|".join(
        [
            str(getattr(snap, "p0_version", "") or P0_VERSION),
            str(snap.guard_state or ""),
            _norm_trend_perm(str(snap.trend_long_permission or "")),
            _norm_trend_perm(str(snap.trend_short_permission or "")),
            "1" if bool(getattr(snap, "grants_trend_entry", False)) else "0",
        ]
    )
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def evaluate_trend_permission(
    snap: GuardSnapshot,
    *,
    side: str,
    engine_source: str = "",
    entry_mode: str = "",
    symbol: str = "",
    now: float | None = None,
) -> tuple[bool, str, dict[str, str]]:
    """TREND/FAST_PROBE grant. Explicit DENY is not OR-covered by grants_trend_entry.

    grants_trend_entry is a coarse flag only. Directional ALLOW/DENY is the
    unique open permission. Missing/unknown/stale permission fail-closed.
    Expiry is 0: enqueue ALLOW is not final; submit must re-read the snapshot.
    """
    sd = str(side or "").upper().strip()
    if sd in {"BUY"}:
        sd = "LONG"
    if sd in {"SELL"}:
        sd = "SHORT"
    as_of = float(now if now is not None else time.time())
    perm = trend_directional_permission(snap, sd)
    decision = {
        "contract_version": TREND_PERMISSION_CONTRACT,
        "symbol": str(symbol or ""),
        "side": sd,
        "origin_engine": str(engine_source or "").upper().strip(),
        "entry_mode": str(entry_mode or "").upper().strip(),
        "permission_snapshot_id": _permission_snapshot_id(snap),
        "as_of": f"{as_of:.3f}",
        "expiry": "0",
        "trend_long_permission": _norm_trend_perm(str(snap.trend_long_permission or "")),
        "trend_short_permission": _norm_trend_perm(str(snap.trend_short_permission or "")),
        "grants_trend_entry": "1" if bool(getattr(snap, "grants_trend_entry", False)) else "0",
        "directional_permission": perm,
        "p0_version": str(getattr(snap, "p0_version", "") or P0_VERSION),
    }
    if perm == "DENY":
        return False, f"P0GuardBlock(TREND_PERMISSION_DENIED,authority=DIRECTIONAL_DENY,{_decision_fields(decision)})", decision
    if perm != "ALLOW":
        return False, f"P0GuardBlock(TREND_PERMISSION_DENIED,authority=PERMISSION_{perm},{_decision_fields(decision)})", decision
    return True, f"OK:P0_TREND_AUTHORIZED({_decision_fields(decision)})", decision


def _decision_fields(decision: dict[str, str]) -> str:
    return (
        f"contract={decision.get('contract_version')} "
        f"snapshot={decision.get('permission_snapshot_id')} "
        f"as_of={decision.get('as_of')} expiry={decision.get('expiry')} "
        f"perm={decision.get('directional_permission')} "
        f"grants={decision.get('grants_trend_entry')}"
    )


def _trend_permission_allows(snap: GuardSnapshot, side: str) -> bool:
    ok, _why, _dec = evaluate_trend_permission(snap, side=side)
    return bool(ok)


def _bias_side_for_open(snap: GuardSnapshot, bias_side: str) -> str:
    """The 24h return does not choose the open side.

    After a stop or a real reversal the impulse reason owns the book.
    Otherwise the live bias stands. A still-red 24h tape must not rewrite it.
    """
    why = str(getattr(snap, "block_reason", "") or "")
    if why.startswith("IMPULSE_4H_REVERSAL") or why.startswith("ENGINE_4H_REVERSAL"):
        return ""
    if why.startswith("IMPULSE_NEW_TREND_UP"):
        return "UP"
    if why.startswith("IMPULSE_NEW_TREND_DOWN"):
        return "DOWN"
    return bias_side


def _engine_opens_side(snap: GuardSnapshot, side: str) -> bool:
    """The 3m engine owns both sides. An older directional lock cannot veto it."""
    why = str(getattr(snap, "block_reason", "") or "")
    sd = str(side or "").upper()
    if why.startswith("ENGINE_4H_REVERSAL"):
        if "stalled=DOWN" in why and sd == "LONG":
            return True
        if "stalled=UP" in why and sd == "SHORT":
            return True
    # IMPULSE_4H_REVERSAL records that the old side stalled. It does not
    # grant the opposite side. NEW_TREND remains a separate grant.
    if why.startswith("IMPULSE_NEW_TREND_UP") and sd == "LONG":
        return True
    if why.startswith("IMPULSE_NEW_TREND_DOWN") and sd == "SHORT":
        return True
    return False


def _impulse_blocks_side(snap: GuardSnapshot, side: str) -> str:
    """Old impulse side stays closed after the engine has switched.

    This runs before follow-turn, counter-lean, and aligned-MR shortcuts.
    """
    why = str(getattr(snap, "block_reason", "") or "")
    sd = str(side or "").upper()
    if why.startswith("IMPULSE_4H_REVERSAL") or why.startswith("ENGINE_4H_REVERSAL"):
        if "stalled=DOWN" in why and sd == "SHORT":
            return why
        if "stalled=UP" in why and sd == "LONG":
            return why
    if why.startswith("IMPULSE_NEW_TREND_UP") and sd == "SHORT":
        return why
    if why.startswith("IMPULSE_NEW_TREND_DOWN") and sd == "LONG":
        return why
    return ""


def _directional_state_bans(snap: GuardSnapshot, side: str) -> bool:
    """Authoritative DIRECTIONAL ban. OFF, a premise lean, and a reversal grant are not this ban."""
    st = str(getattr(snap, "guard_state", "") or "")
    sd = str(side or "").upper()
    return (st == GUARD_DOWN and sd == "LONG") or (st == GUARD_UP and sd == "SHORT")


def check_open(
    *,
    side: str,
    engine_source: str = "",
    entry_mode: str = "",
    is_add: bool = False,
) -> tuple[bool, str]:
    """Open gate for MR / TREND / FAST_PROBE / add / re-entry.

    DIRECTIONAL does not grant TREND. STALE and TRANSITION_LOCK fail-close
    new opens. This gate does not flatten existing lots.
    Counter-lean is an MR grant only and must not skip TREND permission.
    It also must not override an explicit DIRECTIONAL ban: DOWN bans new
    longs, UP bans new shorts. OFF and with-direction opens are unchanged.
    A live bias does not veto the fade when the guard state itself has no ban.
    """
    if not guard_enabled():
        return True, "OK"
    sd = str(side or "").upper().strip()
    if sd in {"BUY"}:
        sd = "LONG"
    if sd in {"SELL"}:
        sd = "SHORT"
    snap = DirectionalGuardManager.get().snapshot()
    src = str(engine_source or "").upper().strip()
    mode = str(entry_mode or "").upper().strip()
    fields = (
        f"market_direction={snap.market_direction} valid_count={snap.valid_count} "
        f"direction_ratio={snap.direction_ratio:.3f} median_return={snap.median_return:.5f} "
        f"guard_state={snap.guard_state} blocked_side={snap.blocked_side} "
        f"block_reason={snap.block_reason} entry_mode={mode or '-'} is_add={int(bool(is_add))}"
    )
    if snap.guard_state == GUARD_STALE:
        logger.info("P0Guard block STALE side=%s src=%s %s", sd, src, fields)
        return False, f"P0GuardStale({snap.block_reason})"
    if snap.guard_state == GUARD_LOCK:
        logger.info("P0Guard block LOCK side=%s src=%s %s", sd, src, fields)
        return False, f"P0GuardLock({snap.block_reason},{fields})"
    if sd not in {"LONG", "SHORT"}:
        return True, "OK"
    why_impulse = _impulse_blocks_side(snap, sd)
    if why_impulse:
        logger.info("P0Guard block impulse engine side=%s src=%s %s", sd, src, fields)
        return False, f"P0GuardBlock({why_impulse},{fields})"
    if _engine_opens_side(snap, sd) and not is_trend_open_source(src, mode):
        return True, f"OK:ENGINE_OWNS_SIDE({sd})"
    if not is_trend_open_source(src, mode):
        bias_side = _bias_side_for_open(snap, live_open_bias_side())
        if bias_side in {"UP", "DOWN"}:
            with_side = "LONG" if bias_side == "UP" else "SHORT"
            # Counter-lean is the MR fade. It must stay reachable when the
            # live bias points the other way; any other opposite side still
            # fails here, before the grant below.
            if sd == with_side:
                return True, f"OK:OPEN_FOLLOWS_TURN({bias_side})"
            if sd != counter_to_lean_side(snap):
                logger.info(
                    "P0Guard block stale side=%s bias=%s src=%s %s",
                    sd, bias_side, src, fields,
                )
                return False, f"P0GuardBlock(OPEN_FOLLOWS_TURN,bias={bias_side},{fields})"
    ct = counter_to_lean_side(snap)
    if ct and sd == ct and not is_trend_open_source(src, mode):
        if _directional_state_bans(snap, sd):
            logger.info("P0Guard block explicit ban before counter side=%s src=%s %s", sd, src, fields)
            return False, f"P0GuardBlock(EXPLICIT_DIRECTIONAL_BAN,{fields})"
        logger.info("P0Guard counter-lean allowed side=%s src=%s %s", sd, src, fields)
        return True, f"OK:P0_COUNTER_TREND({ct})"
    # MR premise describes whether range reversion is valid. It must not veto
    # an independently authorized TREND entry in the active P0 direction.
    # DIRECTIONAL alignment is not itself a TREND grant. FAST_PROBE must use
    # the unique directional TREND permission, same as every other TREND origin.
    if is_trend_open_source(src, mode):
        ok_p, why_p, _dec = evaluate_trend_permission(
            snap, side=sd, engine_source=src, entry_mode=mode
        )
        if not ok_p:
            logger.info("P0Guard block TREND permission side=%s src=%s %s", sd, src, fields)
            return False, why_p
        if (
            (snap.guard_state == GUARD_UP and sd == "SHORT")
            or (snap.guard_state == GUARD_DOWN and sd == "LONG")
        ):
            return False, f"P0GuardBlock(TREND_COUNTER_DIRECTION,{fields})"
        ss = str(getattr(snap, "strong_side", "") or "").upper()
        if (
            str(getattr(snap, "rev_grade", "") or "").upper() == "STRONG"
            and (
                (ss == "UP" and sd == "LONG")
                or (ss == "DOWN" and sd == "SHORT")
            )
        ):
            return True, "OK:P0_STRONG_TREND"
        return True, why_p
    aligned_broken_ok = (
        aligned_mr_enabled()
        and mode == ALIGNED_MR_MODE
        and str(snap.mr_premise or "").upper() == "BROKEN"
        and (
            (
                sd == "LONG"
                and str(snap.mr_lean).upper() == "UP"
                and snap.guard_state in {GUARD_UP, GUARD_OFF}
            )
            or (
                sd == "SHORT"
                and str(snap.mr_lean).upper() == "DOWN"
                and snap.guard_state in {GUARD_DOWN, GUARD_OFF}
            )
        )
    )
    if aligned_broken_ok:
        return True, "OK:P0_ALIGNED_MR_BROKEN_WITH_DIRECTION"
    if snap.blocked_side in {sd, "BOTH"}:
        logger.info("P0Guard block side=%s src=%s %s", sd, src, fields)
        return False, f"P0GuardBlock({snap.block_reason},{fields})"
    if src in {"", "MR", "MEAN_REVERSION", "FAST_PROBE"} or src.startswith("MR"):
        perm = snap.mr_short_permission if sd == "SHORT" else snap.mr_long_permission
        if str(perm or "").upper() == "DENY":
            logger.info("P0Guard block MR perm side=%s src=%s %s", sd, src, fields)
            return False, f"P0GuardBlock({snap.block_reason},{fields})"
    return True, "OK"


def check_trend_invalidation(
    *,
    side: str = "",
    entry_price: float = 0.0,
    stop_loss: float = 0.0,
    engine_source: str = "",
) -> tuple[bool, str]:
    """Until P4 position gate, TREND opens need a named stop/invalidation."""
    if not guard_enabled():
        return True, "OK"
    if not env_truthy("V5_P0_TREND_REQUIRE_INVALIDATION", "1"):
        return True, "OK"
    src = str(engine_source or "").upper().strip()
    if src != "TREND":
        return True, "OK"
    sd = str(side or "").upper().strip()
    if sd in {"BUY"}:
        sd = "LONG"
    if sd in {"SELL"}:
        sd = "SHORT"
    try:
        px = float(entry_price or 0.0)
        sl = float(stop_loss or 0.0)
    except (TypeError, ValueError):
        px = sl = 0.0
    if px <= 0 or sl <= 0:
        return False, "P0TrendNoInvalidation"
    if sd == "LONG" and sl >= px:
        return False, "P0TrendInvalidationWrongSide"
    if sd == "SHORT" and sl <= px:
        return False, "P0TrendInvalidationWrongSide"
    return True, "OK"


def first_screen_payload(snap: GuardSnapshot | None = None) -> dict[str, str]:
    """Restart first screen. DIRECTIONAL does not authorize TREND."""
    snap = snap or last_directional_guard()
    st = str(snap.guard_state or GUARD_STALE)
    prem = str(getattr(snap, "mr_premise", "") or "")
    lean = str(getattr(snap, "mr_lean", "") or "")
    if st == GUARD_DOWN:
        market = "方向性下行"
        action = "逆趋势多加难且仅1份额；顺向空正常"
        trend = "尚未授权；顺势回踩小仓MR可开"
        if str(getattr(snap, "rev_grade", "") or "").upper() == "STRONG":
            trend = "强趋势（小时≥2%或3m≥1%，且共振+量能）"
        if prem == "UNKNOWN":
            action = "保守止血·双侧MR停开（未证明空头也失效）"
            trend = "尚未授权；判断能力未验证"
        elif prem == "BROKEN" and lean != "DOWN":
            action = "保守止血·双侧MR停开（未证明空头也失效）"
            trend = "尚未授权；判断能力未验证"
        chase = "禁止"
    elif st == GUARD_UP:
        market = "方向性上行"
        action = "逆趋势空加难且仅1份额；顺向多正常"
        trend = "尚未授权；顺势回踩小仓MR可开"
        if str(getattr(snap, "rev_grade", "") or "").upper() == "STRONG":
            trend = "强趋势（小时≥2%或3m≥1%，且共振+量能）"
        if prem == "UNKNOWN":
            action = "保守止血·双侧MR停开（未证明多头也失效）"
            trend = "尚未授权；判断能力未验证"
        elif prem == "BROKEN" and lean != "UP":
            action = "保守止血·双侧MR停开（未证明多头也失效）"
            trend = "尚未授权；判断能力未验证"
        chase = "禁止"
    elif st == GUARD_LOCK:
        market = "方向冲突·冷静期"
        action = "双向新开暂停"
        trend = "尚未授权"
        chase = "禁止"
    elif st == GUARD_OFF:
        if prem == "BROKEN":
            market = "小时未确认·MR前提BROKEN"
            short_ok = str(getattr(snap, "mr_short_permission", "") or "").upper() == "ALLOW"
            long_ok = str(getattr(snap, "mr_long_permission", "") or "").upper() == "ALLOW"
            if lean == "UP" and long_ok:
                action = "保守止血·逆趋势空加难且仅1份额；顺向多可开"
            elif lean == "DOWN" and short_ok:
                action = "保守止血·逆趋势多加难且仅1份额；顺向空可开"
            elif lean in {"UP", "DOWN"}:
                action = "4H反转·无偏多偏空；顺向延续停开"
            else:
                action = "保守止血·双侧停开（未验证）"
        elif prem == "UNKNOWN":
            market = "小时无方向·MR前提未知"
            action = "全禁新开"
        elif prem == "WEAK":
            market = "无小时方向·24h广度偏弱"
            lean = str(getattr(snap, "mr_lean", "") or "")
            if lean == "UP":
                action = "原生4H贴轨；逆趋势空加难且仅1份额"
            elif lean == "DOWN":
                action = "原生4H贴轨；逆趋势多加难且仅1份额"
            else:
                action = "原生4H贴轨，不扩边"
        elif prem == "VALID":
            market = "真震荡正面成立（chop+盘面混合）"
            action = "原生4H贴轨；扩边未授权"
        else:
            market = "小时无方向·真震荡未证明"
            action = "仅原生4H贴轨，不扩边"
        trend = "尚未授权"
        chase = "已知late-bars已关；泛化追单未验证"
    else:
        market = "方向未知·STALE"
        action = "所有新开fail-closed"
        trend = "尚未授权"
        chase = "禁止"
    return {
        "市场": market,
        "动作": action,
        "趋势": trend,
        "追单": chase,
        "现有仓位": "原退出合同管理",
        "guard_state": st,
        "mr_premise": prem or "UNKNOWN",
        "mr_close_policy": str(getattr(snap, "mr_close_policy", "") or ""),
        "judgment_verified": "false",
        "known_late_bars_path": "DISABLED",
        "general_chase_block": "NOT_VALIDATED",
    }


def first_screen_lines(snap: GuardSnapshot | None = None) -> list[str]:
    p = first_screen_payload(snap)
    if p["guard_state"] == GUARD_DOWN:
        lines = [
            f"市场：{p['市场']}",
            f"动作：{p['动作']}",
            "趋势空：尚未授权",
            "顺势回踩：小仓MR（非趋势接管）",
            "追空：禁止",
            f"现有仓位：{p['现有仓位']}",
        ]
        if p.get("mr_premise") in {"BROKEN", "UNKNOWN"}:
            lines[3] = "顺势回踩：停开（MR前提不成立）"
        return lines
    if p["guard_state"] == GUARD_UP:
        lines = [
            f"市场：{p['市场']}",
            f"动作：{p['动作']}",
            "趋势多：尚未授权",
            "顺势回踩：小仓MR（非趋势接管）",
            "追多：禁止",
            f"现有仓位：{p['现有仓位']}",
        ]
        if p.get("mr_premise") in {"BROKEN", "UNKNOWN"}:
            lines[3] = "顺势回踩：停开（MR前提不成立）"
        return lines
    extra = []
    if p.get("mr_premise"):
        extra.append(f"MR前提：{p['mr_premise']}")
    return [
        f"市场：{p['市场']}",
        f"动作：{p['动作']}",
        *extra,
        f"趋势：{p['趋势']}",
        f"追单：{p['追单']}",
        f"现有仓位：{p['现有仓位']}",
    ]
