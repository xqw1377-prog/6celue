"""BTC_REVERSAL_V1 — mid-horizon direction-change event.

Not a shock. Not BOOK_SPINE. Not Major Trend.
Answers: did BTC actually change side and stay there for 10–60 minutes?

    DIRECTION CHANGE + PERSISTENCE + STRUCTURE + VOLUME EXPANSION + RESONANCE
    = BTC_REVERSAL

Shock (30s–5m) stays in engine/btc_shock_reversal.py and must not be rewritten here.
"""

from __future__ import annotations

import math
import os
import threading
import time
from collections import defaultdict, deque
from dataclasses import asdict, dataclass
from typing import Any

BTC = "BTCUSDT"
MAJORS = ("ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT")
WINDOWS_S = (300, 900, 1800, 3600)  # 5 / 15 / 30 / 60m
PRE_END_S = 900
PRE_SPAN_S = 1800

ST_NONE = "NONE"
ST_CAND_UP = "CANDIDATE_UP"
ST_CAND_DOWN = "CANDIDATE_DOWN"
ST_CFM_UP = "CONFIRMING_UP"
ST_CFM_DOWN = "CONFIRMING_DOWN"
ST_CFD_UP = "CONFIRMED_UP"
ST_CFD_DOWN = "CONFIRMED_DOWN"

DIR_UP = "UP"
DIR_DOWN = "DOWN"
DIR_CHOP = "CHOP"

EVT_NONE = "NONE"
EVT_REV_UP = "REVERSAL_UP"
EVT_REV_DOWN = "REVERSAL_DOWN"

REL_NONE = "NONE"
REL_ADVERSE = "ADVERSE"
REL_FAVORABLE = "FAVORABLE"

# Bar: ts_s, open, high, low, close, volume
Bar = tuple[float, float, float, float, float, float]


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError):
        return float(default)


def _env_int(name: str, default: int, *, min_v: int = 0) -> int:
    try:
        n = int(float(os.environ.get(name, str(default)) or default))
    except (TypeError, ValueError):
        n = int(default)
    return max(min_v, n)


def _env_truthy(name: str, default: str = "1") -> bool:
    return str(os.environ.get(name, default) or default).strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def enabled() -> bool:
    return _env_truthy("V5_BTC_REVERSAL_ENABLE", "1")


def _safe(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if math.isnan(x) or math.isinf(x):
        return default
    return x


def _norm_side(side: str) -> str:
    s = str(side or "").upper().strip()
    if s in {"BUY", "LONG"}:
        return "LONG"
    if s in {"SELL", "SHORT"}:
        return "SHORT"
    return s


def _dir_of(state: str) -> str:
    if str(state).endswith("_UP"):
        return DIR_UP
    if str(state).endswith("_DOWN"):
        return DIR_DOWN
    return DIR_CHOP


def _phase_of(state: str) -> str:
    s = str(state or ST_NONE)
    if s.startswith("CONFIRMED_"):
        return "CONFIRMED"
    if s.startswith("CONFIRMING_"):
        return "CONFIRMING"
    if s.startswith("CANDIDATE_"):
        return "CANDIDATE"
    return "NONE"


def _state_for(phase: str, direction: str) -> str:
    if direction not in {DIR_UP, DIR_DOWN}:
        return ST_NONE
    if phase == "CONFIRMED":
        return ST_CFD_UP if direction == DIR_UP else ST_CFD_DOWN
    if phase == "CONFIRMING":
        return ST_CFM_UP if direction == DIR_UP else ST_CFM_DOWN
    if phase == "CANDIDATE":
        return ST_CAND_UP if direction == DIR_UP else ST_CAND_DOWN
    return ST_NONE


def position_relation(side: str, rev_dir: str) -> str:
    sd = _norm_side(side)
    if sd not in {"LONG", "SHORT"} or rev_dir not in {DIR_UP, DIR_DOWN}:
        return REL_NONE
    if rev_dir == DIR_DOWN:
        return REL_ADVERSE if sd == "LONG" else REL_FAVORABLE
    return REL_ADVERSE if sd == "SHORT" else REL_FAVORABLE


def window_return(bars: list[Bar], *, now: float, window_s: int) -> float | None:
    if not bars or window_s <= 0:
        return None
    last = None
    first = None
    start = float(now) - float(window_s)
    for ts, _o, _h, _l, c, _v in bars:
        if c <= 0:
            continue
        if ts <= now:
            last = c
        if ts >= start and first is None:
            first = c
    if first is None or last is None or first <= 0:
        return None
    return last / first - 1.0


def prior_direction(bars: list[Bar], *, now: float) -> str:
    """15–30m local direction *before* the current reversal window."""
    end = float(now) - float(PRE_END_S)
    start = end - float(PRE_SPAN_S)
    px0 = px1 = None
    for ts, _o, _h, _l, c, _v in bars:
        if c <= 0:
            continue
        if start <= ts <= end:
            if px0 is None:
                px0 = c
            px1 = c
    if px0 is None or px1 is None or px0 <= 0:
        return DIR_CHOP
    ret = px1 / px0 - 1.0
    floor = _env_float("V5_BTC_REV_PRE_FLOOR", 0.003)
    if ret >= floor:
        return DIR_UP
    if ret <= -floor:
        return DIR_DOWN
    return DIR_CHOP


def displacement(bars: list[Bar], *, now: float) -> dict[str, Any]:
    """Cumulative 5/15/30/60m move. No single-bar spike required."""
    rets: dict[int, float | None] = {w: window_return(bars, now=now, window_s=w) for w in WINDOWS_S}
    thr = {
        300: _env_float("V5_BTC_REV_DISP_5M", 0.004),
        900: _env_float("V5_BTC_REV_DISP_15M", 0.006),
        1800: _env_float("V5_BTC_REV_DISP_30M", 0.010),
        3600: _env_float("V5_BTC_REV_DISP_60M", 0.012),
    }
    downs = [w for w, r in rets.items() if r is not None and r < 0]
    ups = [w for w, r in rets.items() if r is not None and r > 0]
    if len(downs) > len(ups):
        direction = DIR_DOWN
    elif len(ups) > len(downs):
        direction = DIR_UP
    else:
        direction = DIR_CHOP
    hit = False
    best_w = 0
    best_m = 0.0
    for w, r in rets.items():
        if r is None:
            continue
        if abs(r) >= abs(best_m):
            best_w, best_m = w, r
        if direction == DIR_DOWN and r <= -thr[w]:
            hit = True
        if direction == DIR_UP and r >= thr[w]:
            hit = True
    mag = abs(best_m)
    return {
        "direction": direction,
        "hit": hit,
        "mag": mag,
        "best_w": best_w,
        "ret_5m": rets.get(300),
        "ret_15m": rets.get(900),
        "ret_30m": rets.get(1800),
        "ret_60m": rets.get(3600),
        "n_down": len(downs),
        "n_up": len(ups),
    }


def swing_points(bars: list[Bar], *, wing: int = 2) -> tuple[list[tuple[int, float]], list[tuple[int, float]]]:
    highs: list[tuple[int, float]] = []
    lows: list[tuple[int, float]] = []
    n = len(bars)
    if n < wing * 2 + 1:
        return highs, lows
    for i in range(wing, n - wing):
        h = bars[i][2]
        lo = bars[i][3]
        if all(h + 1e-12 >= bars[j][2] for j in range(i - wing, i + wing + 1)):
            highs.append((i, h))
        if all(lo - 1e-12 <= bars[j][3] for j in range(i - wing, i + wing + 1)):
            lows.append((i, lo))
    return highs, lows


def local_structure(bars: list[Bar]) -> dict[str, Any]:
    """15–30m local structure. DOWN = lower-high + local-low break."""
    window = bars[-24:] if len(bars) > 24 else list(bars)
    highs, lows = swing_points(window, wing=2)
    last_c = window[-1][4] if window else 0.0
    lh = len(highs) >= 2 and highs[-1][1] + 1e-12 < highs[-2][1]
    hl = len(lows) >= 2 and lows[-1][1] > lows[-2][1] + 1e-12
    ref_lows = lows
    if lows and lows[-1][0] >= len(window) - 2 and len(lows) >= 2:
        ref_lows = lows[:-1]
    ll_break = bool(ref_lows) and last_c < ref_lows[-1][1] - 1e-12
    ref_highs = highs
    if highs and highs[-1][0] >= len(window) - 2 and len(highs) >= 2:
        ref_highs = highs[:-1]
    hh_break = bool(ref_highs) and last_c > ref_highs[-1][1] + 1e-12
    return {
        "lower_high": lh,
        "higher_low": hl,
        "low_break": ll_break,
        "high_break": hh_break,
        "down_full": bool(lh and ll_break),
        "up_full": bool(hl and hh_break),
        "down_partial": bool(lh or ll_break),
        "up_partial": bool(hl or hh_break),
    }


def volume_expansion(bars: list[Bar], direction: str, *, recent_n: int = 10, base_n: int = 20) -> float:
    """Expansion along the new side, not a single-bar spike."""
    need = recent_n + max(8, base_n // 2)
    if len(bars) < need or direction not in {DIR_UP, DIR_DOWN}:
        return 0.0
    recent = bars[-recent_n:]
    base = bars[-(recent_n + base_n):-recent_n] if len(bars) >= recent_n + base_n else bars[:-recent_n]
    if not base:
        return 0.0
    base_avg = sum(_safe(b[5]) for b in base) / max(1, len(base))
    if base_avg <= 0:
        return 0.0
    if direction == DIR_DOWN:
        side = [b[5] for b in recent if b[4] < b[1]]
    else:
        side = [b[5] for b in recent if b[4] > b[1]]
    recent_avg = (sum(side) / len(side)) if side else (sum(b[5] for b in recent) / max(1, len(recent)))
    return recent_avg / base_avg


def resonance_from_returns(
    returns: dict[str, float],
    direction: str,
    *,
    btc_ret: float,
    weights: dict[str, float] | None = None,
) -> dict[str, float]:
    if direction not in {DIR_UP, DIR_DOWN}:
        return {"n": 0.0, "breadth": 0.0, "vw_breadth": 0.0, "majors": 0.0, "propagation": 0.0}
    want = -1 if direction == DIR_DOWN else 1
    n = 0
    same = 0
    w_tot = 0.0
    w_same = 0.0
    abs_same: list[float] = []
    maj_n = 0
    maj_same = 0
    for sym, r in returns.items():
        if str(sym).upper() == BTC:
            continue
        if abs(_safe(r)) < 1e-8:
            continue
        n += 1
        sign = 1 if r > 0 else -1
        w = max(0.0, _safe((weights or {}).get(str(sym).upper(), 1.0), 1.0))
        w_tot += w
        if sign == want:
            same += 1
            w_same += w
            abs_same.append(abs(r))
        if str(sym).upper() in MAJORS:
            maj_n += 1
            if sign == want:
                maj_same += 1
    breadth = same / n if n else 0.0
    vw = w_same / w_tot if w_tot > 0 else 0.0
    majors = maj_same / maj_n if maj_n else 0.0
    prop = 0.0
    if abs_same and abs(_safe(btc_ret)) > 1e-8:
        mid = sorted(abs_same)[len(abs_same) // 2]
        if mid > abs(btc_ret):
            prop = 1.0
    return {
        "n": float(n),
        "breadth": breadth,
        "vw_breadth": vw,
        "majors": majors,
        "propagation": prop,
    }


def h1_break_min() -> float:
    """Hourly reverse that flattens with-trend and changes lean. Default 1%."""
    return _env_float("V5_BTC_REV_H1_BREAK", 0.01)


def h1_strong_min() -> float:
    """Hourly reverse that is a strong trend. Default 2%."""
    return _env_float("V5_BTC_REV_H1_STRONG", 0.02)


def sharp_3m_min() -> float:
    """3-minute sharp reverse. Default 0.5%. Needs resonance + volume."""
    return _env_float("V5_BTC_REV_SHARP_3M", 0.005)


def sharp_3m_strong_min() -> float:
    """3-minute reverse that is a strong trend. Default 1%."""
    return _env_float("V5_BTC_REV_SHARP_3M_STRONG", 0.01)


def _reso_vol_ok(vol: float, breadth: float) -> bool:
    need_v = _env_float("V5_BTC_REV_VOL_EXPANSION", 1.30)
    need_b = _env_float("V5_BTC_REV_BREADTH", 0.60)
    return _safe(vol) + 1e-12 >= need_v and _safe(breadth) + 1e-12 >= need_b


def _grade_abs(mag: float, clear: float, strong: float) -> str:
    m = abs(_safe(mag))
    s = float(strong or 0.0)
    c = float(clear or 0.0)
    if s > 0.0 and m + 1e-12 >= s:
        return "strong"
    if c > 0.0 and m + 1e-12 >= c:
        return "clear"
    return "none"


def _better_grade(a: str, b: str) -> str:
    rank = {"none": 0, "clear": 1, "strong": 2}
    return a if rank.get(str(a or "none"), 0) >= rank.get(str(b or "none"), 0) else b


def grade_h1_move(ret: float, *, vol: float = 0.0, breadth: float = 0.0) -> str:
    """Hourly reverse: clear ≥1%. Strong ≥2% and only with resonance + volume."""
    mag = abs(_safe(ret))
    if mag + 1e-12 >= h1_strong_min() and _reso_vol_ok(vol, breadth):
        return "strong"
    if mag + 1e-12 >= h1_break_min():
        return "clear"
    return "none"


def grade_sharp_3m(*, ret_3m: float, vol: float, breadth: float) -> str:
    """3m reverse only counts with same-side resonance and volume expansion.

    Clear ≥0.5%. Strong ≥1%. No resonance/volume → not a reverse.
    """
    if not _reso_vol_ok(vol, breadth):
        return "none"
    return _grade_abs(ret_3m, sharp_3m_min(), sharp_3m_strong_min())


def reversal_grade(facts: dict[str, Any]) -> str:
    """Flatten + trend change: hourly ≥1%, or 3m ≥0.5% + resonance + volume.

    Strong trend: hourly ≥2% or 3m ≥1%, and resonance + volume are required.
    """
    direction = str(facts.get("direction") or DIR_CHOP)
    if direction not in {DIR_UP, DIR_DOWN}:
        return "none"
    pre = str(facts.get("pre_dir") or DIR_CHOP)
    if pre == direction:
        return "none"
    vol = _safe(facts.get("vol_ratio"))
    breadth = _safe(facts.get("breadth"))
    g = grade_h1_move(_safe(facts.get("ret_60m")), vol=vol, breadth=breadth)
    g = _better_grade(
        g,
        grade_sharp_3m(ret_3m=_safe(facts.get("ret_3m")), vol=vol, breadth=breadth),
    )
    return g


def evidence_level(facts: dict[str, Any]) -> int:
    """0 none / 1 candidate / 2 confirming / 3 confirmed. Age is applied in step_state.

    Confirmed is only the two product bars (H1 1% or 3m 0.5%+resonance+volume).
    """
    direction = str(facts.get("direction") or DIR_CHOP)
    if direction not in {DIR_UP, DIR_DOWN}:
        return 0
    pre = str(facts.get("pre_dir") or DIR_CHOP)
    if pre == direction:
        return 0
    g = reversal_grade(facts)
    if g in {"clear", "strong"}:
        return 3
    disp_hit = bool(facts.get("disp_hit"))
    mag = _safe(facts.get("disp_mag"))
    struct_partial = bool(facts.get("struct_partial"))
    vol = _safe(facts.get("vol_ratio"))
    breadth = _safe(facts.get("breadth"))
    need_v = _env_float("V5_BTC_REV_VOL_EXPANSION", 1.30)
    need_b = _env_float("V5_BTC_REV_BREADTH", 0.60)
    soft_v = max(1.05, need_v - 0.15)
    soft_b = max(0.45, need_b - 0.05)
    start_mag = _env_float("V5_BTC_REV_CAND_DISP", 0.004)

    if not (disp_hit or struct_partial or mag >= start_mag):
        return 0
    confirming = (
        (disp_hit or struct_partial)
        and breadth + 1e-12 >= soft_b
        and (vol + 1e-12 >= soft_v or disp_hit)
    )
    if confirming:
        return 2
    return 1


def step_state(
    state: str,
    facts: dict[str, Any],
    *,
    age_s: float,
    consec_fail: int,
) -> tuple[str, int]:
    direction = str(facts.get("direction") or DIR_CHOP)
    ev = evidence_level(facts)
    cur = str(state or ST_NONE)
    cur_dir = _dir_of(cur)
    cur_phase = _phase_of(cur)
    fail_n = _env_int("V5_BTC_REV_EXIT_N", 2, min_v=1)
    confirming_s = _env_float("V5_BTC_REV_CONFIRMING_S", 360.0)
    confirmed_s = _env_float("V5_BTC_REV_CONFIRMED_S", 720.0)

    if ev <= 0 or direction == DIR_CHOP:
        nxt_fail = consec_fail + 1
        if cur == ST_NONE or nxt_fail >= fail_n:
            return ST_NONE, nxt_fail
        if cur_phase == "CONFIRMED":
            return _state_for("CONFIRMING", cur_dir), nxt_fail
        if cur_phase == "CONFIRMING":
            return _state_for("CANDIDATE", cur_dir), nxt_fail
        return ST_NONE, nxt_fail

    if cur_dir in {DIR_UP, DIR_DOWN} and direction != cur_dir:
        return _state_for("CANDIDATE", direction), 0

    if ev >= 3 and age_s + 1e-9 >= confirmed_s:
        return _state_for("CONFIRMED", direction), 0
    if ev >= 2 and age_s + 1e-9 >= confirming_s:
        return _state_for("CONFIRMING", direction), 0
    if ev >= 1:
        if cur_phase in {"CONFIRMING", "CONFIRMED"} and direction == cur_dir:
            return cur, 0
        return _state_for("CANDIDATE", direction), 0
    return ST_NONE, consec_fail + 1


def blocks_new_open(
    side: str,
    snap: "BtcReversalSnapshot",
    *,
    resume_with_trend: bool = False,
) -> bool:
    if not enabled() or snap is None:
        return False
    if _phase_of(snap.state) not in {"CONFIRMING", "CONFIRMED"}:
        return False
    if _phase_of(snap.state) == "CONFIRMING":
        # 20bp bounce must not 禁空 a 21-red book. CONFIRMED still blocks.
        min_disp = _env_float("V5_BTC_REV_BLOCK_DISP", 0.008)
        if float(getattr(snap, "disp_mag", 0.0) or 0.0) + 1e-12 < min_disp:
            return False
    if resume_with_trend and position_relation(side, snap.direction) == REL_ADVERSE:
        return False
    return position_relation(side, snap.direction) == REL_ADVERSE


def position_exit_action(
    *,
    side: str,
    current_r: float,
    hold_bars: int,
    snap: "BtcReversalSnapshot",
    bar_with_position: bool = False,
    with_higher_tf: bool = False,
) -> str:
    """none | tighten_be | reduce_50 | reduce_70 | full_close.

    Only CONFIRMED unlocks flatten. Underwater may full-close (unlike shock CONFIRMED).
    Scratch lots still wait min-hold bars.
    A bar that has already turned back with the lot does not full-close.
    A with-trend lot is not full-closed by a time-aged confirm that has no grade.
    """
    if not enabled() or snap is None:
        return "none"
    if _phase_of(snap.state) != "CONFIRMED":
        return "none"
    if position_relation(side, snap.direction) != REL_ADVERSE:
        return "none"
    min_hold = _env_int("V5_BTC_REVERSAL_MIN_HOLD_BARS", 8, min_v=0)
    if int(hold_bars or 0) < min_hold:
        return "none"
    r = _safe(current_r)
    if r > 1.0:
        return "reduce_70"
    if r > 0.5:
        return "reduce_50"
    if r > 0.0:
        return "tighten_be"
    if bar_with_position:
        return "none"
    grade = str(getattr(snap, "rev_grade", "") or "").upper()
    if with_higher_tf and grade not in {"CLEAR", "STRONG"}:
        return "none"
    return "full_close"


@dataclass
class BtcReversalSnapshot:
    ts: float = 0.0
    state: str = ST_NONE
    direction: str = DIR_CHOP
    pre_dir: str = DIR_CHOP
    event: str = EVT_NONE
    age_s: float = 0.0
    evidence: int = 0
    score: float = 0.0
    disp_hit: bool = False
    disp_mag: float = 0.0
    best_window_s: int = 0
    ret_5m: float = 0.0
    ret_15m: float = 0.0
    ret_30m: float = 0.0
    ret_60m: float = 0.0
    ret_3m: float = 0.0
    rev_grade: str = "NONE"
    lower_high: bool = False
    low_break: bool = False
    struct_full: bool = False
    vol_ratio: float = 0.0
    breadth: float = 0.0
    vw_breadth: float = 0.0
    majors: float = 0.0
    propagation: float = 0.0
    version: int = 0
    reason: str = "init"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["name"] = "BTC_REVERSAL"
        return d


def empty_snapshot(ts: float = 0.0, reason: str = "init") -> BtcReversalSnapshot:
    return BtcReversalSnapshot(ts=float(ts or 0.0), reason=str(reason or ""))


def _score(facts: dict[str, Any], age_s: float) -> float:
    mag = _safe(facts.get("disp_mag"))
    disp = min(100.0, mag / 0.015 * 100.0)
    struct = 100.0 if facts.get("struct_full") else (50.0 if facts.get("struct_partial") else 0.0)
    vol = min(100.0, max(0.0, (_safe(facts.get("vol_ratio")) - 1.0) / 1.0 * 100.0))
    reso = min(100.0, _safe(facts.get("breadth")) * 100.0 + _safe(facts.get("propagation")) * 15.0)
    persist = min(100.0, max(0.0, age_s) / 720.0 * 100.0)
    return max(0.0, min(100.0, 0.25 * disp + 0.25 * struct + 0.20 * vol + 0.20 * reso + 0.10 * persist))


class BtcReversalManager:
    _instance: BtcReversalManager | None = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self._mu = threading.Lock()
        self._bars: deque[Bar] = deque(maxlen=120)
        self._ticks: dict[str, deque[tuple[float, float]]] = defaultdict(lambda: deque(maxlen=240))
        self._weights: dict[str, float] = {}
        self._snap = empty_snapshot(time.time(), "init")
        self._state = ST_NONE
        self._state_since = 0.0
        self._last_obs_ts = 0.0
        self._consec_fail = 0
        self._latched_pre = DIR_CHOP
        self._latched_dir = DIR_CHOP

    @classmethod
    def get(cls) -> "BtcReversalManager":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls._instance = None

    def snapshot(self) -> BtcReversalSnapshot:
        with self._mu:
            return BtcReversalSnapshot(**asdict(self._snap))

    def feed_btc_bar(
        self,
        ts: float,
        open_: float,
        high: float,
        low: float,
        close: float,
        volume: float,
    ) -> None:
        ts_s = float(ts or 0.0)
        if ts_s > 1e12:
            ts_s = ts_s / 1000.0
        c = _safe(close)
        if ts_s <= 0 or c <= 0:
            return
        bar: Bar = (ts_s, _safe(open_, c), _safe(high, c), _safe(low, c), c, max(0.0, _safe(volume)))
        with self._mu:
            if self._bars and abs(self._bars[-1][0] - ts_s) < 1.0:
                self._bars[-1] = bar
            else:
                self._bars.append(bar)

    def feed_quote(self, symbol: str, ts: float, price: float, *, weight: float = 0.0) -> None:
        px = _safe(price)
        ts_s = float(ts or 0.0)
        if ts_s > 1e12:
            ts_s = ts_s / 1000.0
        if px <= 0 or ts_s <= 0:
            return
        sym = str(symbol or "").upper()
        with self._mu:
            self._ticks[sym].append((ts_s, px))
            if weight > 0:
                self._weights[sym] = float(weight)

    def feed_quotes(self, quotes: dict[str, float], *, ts: float, weights: dict[str, float] | None = None) -> None:
        for sym, px in (quotes or {}).items():
            self.feed_quote(sym, ts, px, weight=_safe((weights or {}).get(str(sym).upper(), 0.0)))

    def evaluate(self, *, ts: float | None = None, force: bool = False) -> BtcReversalSnapshot:
        obs_s = _env_float("V5_BTC_REV_OBS_S", 180.0)
        now = float(ts or 0.0)
        with self._mu:
            if now <= 0 and self._bars:
                now = float(self._bars[-1][0])
            if (
                not force
                and self._last_obs_ts > 0
                and now > 0
                and (now - self._last_obs_ts) < obs_s
            ):
                s = self._snap
                s.age_s = max(0.0, now - self._state_since) if self._state_since else s.age_s
                if now > float(s.ts or 0.0):
                    s.ts = now
                return BtcReversalSnapshot(**asdict(s))

            bars = list(self._bars)
            if len(bars) < 8:
                self._snap = empty_snapshot(now, "insufficient_btc_bars")
                return BtcReversalSnapshot(**asdict(self._snap))

            disp = displacement(bars, now=now)
            live_pre = prior_direction(bars, now=now)
            struct = local_structure(bars)
            direction = str(disp.get("direction") or DIR_CHOP)
            if self._state == ST_NONE or _dir_of(self._state) != direction:
                pre = live_pre
            else:
                pre = self._latched_pre if self._latched_dir == direction else live_pre
            vol = volume_expansion(bars, direction)
            alt_ret: dict[str, float] = {}
            for sym, ticks in self._ticks.items():
                if sym == BTC:
                    continue
                xs = list(ticks)
                r = _tick_return(xs, now=now, window_s=1800)
                if r is not None:
                    alt_ret[sym] = r
            btc_30 = _safe(disp.get("ret_30m"))
            reso = resonance_from_returns(
                alt_ret, direction, btc_ret=btc_30, weights=self._weights,
            )
            down = direction == DIR_DOWN
            ret_3m = window_return(bars, now=now, window_s=180)
            facts = {
                "direction": direction,
                "pre_dir": pre,
                "disp_hit": bool(disp.get("hit")),
                "disp_mag": _safe(disp.get("mag")),
                "ret_3m": _safe(ret_3m),
                "ret_60m": _safe(disp.get("ret_60m")),
                "struct_full": bool(struct["down_full"] if down else struct["up_full"]),
                "struct_partial": bool(struct["down_partial"] if down else struct["up_partial"]),
                "vol_ratio": vol,
                "breadth": reso["breadth"],
                "propagation": reso["propagation"],
            }
            ev = evidence_level(facts)
            grade = reversal_grade(facts)
            if self._state == ST_NONE or _dir_of(self._state) != direction:
                age = 0.0
            else:
                age = max(0.0, now - self._state_since) if self._state_since else 0.0
            nxt, fail_n = step_state(
                self._state, facts, age_s=age, consec_fail=self._consec_fail,
            )
            if nxt != self._state:
                self._state_since = now
                age = 0.0
            if nxt == ST_NONE:
                self._latched_pre = DIR_CHOP
                self._latched_dir = DIR_CHOP
            elif self._latched_dir != _dir_of(nxt):
                self._latched_pre = pre
                self._latched_dir = _dir_of(nxt)
            self._state = nxt
            self._consec_fail = fail_n
            self._last_obs_ts = now
            phase = _phase_of(nxt)
            event = EVT_NONE
            if phase in {"CONFIRMING", "CONFIRMED"}:
                event = EVT_REV_DOWN if _dir_of(nxt) == DIR_DOWN else EVT_REV_UP
            self._snap = BtcReversalSnapshot(
                ts=now,
                state=nxt,
                direction=_dir_of(nxt),
                pre_dir=pre,
                event=event,
                age_s=round(age, 1),
                evidence=ev,
                score=round(_score(facts, age), 2),
                disp_hit=bool(disp.get("hit")),
                disp_mag=round(_safe(disp.get("mag")) * 100.0, 4),
                best_window_s=int(disp.get("best_w") or 0),
                ret_5m=round(_safe(disp.get("ret_5m")) * 100.0, 4),
                ret_15m=round(_safe(disp.get("ret_15m")) * 100.0, 4),
                ret_30m=round(_safe(disp.get("ret_30m")) * 100.0, 4),
                ret_60m=round(_safe(disp.get("ret_60m")) * 100.0, 4),
                ret_3m=round(_safe(ret_3m) * 100.0, 4),
                rev_grade=str(grade or "none").upper(),
                lower_high=bool(struct["lower_high"] if down else struct["higher_low"]),
                low_break=bool(struct["low_break"] if down else struct["high_break"]),
                struct_full=bool(facts["struct_full"]),
                vol_ratio=round(vol, 3),
                breadth=round(reso["breadth"], 4),
                vw_breadth=round(reso["vw_breadth"], 4),
                majors=round(reso["majors"], 4),
                propagation=round(reso["propagation"], 3),
                version=int(getattr(self._snap, "version", 0) or 0) + 1,
                reason=f"{nxt}|ev={ev}|pre={pre}",
            )
            return BtcReversalSnapshot(**asdict(self._snap))


def _tick_return(ticks: list[tuple[float, float]], *, now: float, window_s: int) -> float | None:
    if not ticks or window_s <= 0:
        return None
    start = float(now) - float(window_s)
    last_ts, last_px = ticks[-1]
    if last_px <= 0:
        return None
    if last_ts < start - 5.0:
        now = last_ts
        start = now - float(window_s)
    px0 = None
    for ts, px in ticks:
        if ts >= start and px > 0:
            px0 = px
            break
    if px0 is None or px0 <= 0:
        return None
    return last_px / px0 - 1.0
