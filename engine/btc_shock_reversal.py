"""BTC_SHOCK_REVERSAL_V1 — short-horizon market shock detector.

Not a trend indicator. Single fact source for exit / ghost / entry.
Semantics frozen; numeric defaults are experimental.
"""

from __future__ import annotations

import math
import os
import threading
import time
from collections import defaultdict, deque
from dataclasses import asdict, dataclass
from typing import Any, Iterable

BTC = "BTCUSDT"
MAJORS = ("ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT")
WINDOWS_S = (60, 180, 300)
PRE_WINDOW_S = 900

LEVEL_NORMAL = "NORMAL"
LEVEL_WATCH = "WATCH"
LEVEL_CONFIRMED = "CONFIRMED"
LEVEL_EXTREME = "EXTREME"

EVT_NONE = "NONE"
EVT_REV_UP = "SHOCK_REVERSAL_UP"
EVT_REV_DOWN = "SHOCK_REVERSAL_DOWN"
EVT_CONT_UP = "SHOCK_CONTINUATION_UP"
EVT_CONT_DOWN = "SHOCK_CONTINUATION_DOWN"

REL_NONE = "NONE"
REL_ADVERSE = "ADVERSE"
REL_FAVORABLE = "FAVORABLE"

DIR_UP = "UP"
DIR_DOWN = "DOWN"
DIR_CHOP = "CHOP"


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError):
        return float(default)


def _env_truthy(name: str, default: str = "1") -> bool:
    return str(os.environ.get(name, default) or default).strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def enabled() -> bool:
    return _env_truthy("V5_BTC_SHOCK_REVERSAL_ENABLE", "1")


def merge_live_quotes(
    ticker: dict | None = None,
    agent_prices: dict[str, float] | None = None,
) -> tuple[dict[str, float], dict[str, float]]:
    """Ticker 24h can 418; live agent last_price still refreshes the shock clock.

    Agent marks overwrite ticker so a stale cached 24h book cannot freeze snapshot.ts.
    """
    quotes: dict[str, float] = {}
    weights: dict[str, float] = {}
    for row_sym, row in (ticker or {}).items():
        if not isinstance(row, dict):
            continue
        px = _safe(row.get("lastPrice"))
        if px <= 0:
            continue
        su = str(row_sym or "").upper().strip()
        if not su:
            continue
        quotes[su] = px
        qv = _safe(row.get("quoteVolume"))
        if qv > 0:
            weights[su] = qv
    for sym, px in (agent_prices or {}).items():
        p = _safe(px)
        if p <= 0:
            continue
        su = str(sym or "").upper().strip()
        if su:
            quotes[su] = p
    return quotes, weights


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


def window_return(ticks: list[tuple[float, float]], *, now: float, window_s: int) -> float | None:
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


def expected_abs_move(sample_abs: Iterable[float]) -> float:
    xs = sorted(_safe(x) for x in sample_abs if _safe(x) > 0)
    if len(xs) < 8:
        return 0.0
    return xs[len(xs) // 2]


def dynamic_abs_threshold(expected: float, *, floor: float | None = None, k: float | None = None) -> float:
    fl = _env_float("V5_BTC_SHOCK_ABS_FLOOR", 0.0045) if floor is None else float(floor)
    kk = _env_float("V5_BTC_SHOCK_SIGMA_K", 3.0) if k is None else float(k)
    return max(fl, kk * max(expected, 0.0))


def move_sigma(move: float, expected: float) -> float:
    exp = max(_safe(expected), 1e-6)
    return abs(_safe(move)) / exp


def price_shock_hit(move: float, expected: float) -> bool:
    thr = dynamic_abs_threshold(expected)
    return abs(_safe(move)) + 1e-12 >= thr


def price_shock_score(move: float, expected: float) -> float:
    if not price_shock_hit(move, expected):
        return 0.0
    sig = move_sigma(move, expected)
    return max(0.0, min(100.0, (sig / 5.0) * 80.0 + (abs(move) / 0.01) * 20.0))


def volume_score(ratio: float, *, need: float = 2.0) -> float:
    r = max(0.0, _safe(ratio))
    if r <= 0:
        return 0.0
    if r < need:
        return max(0.0, min(40.0, (r / need) * 40.0))
    return max(40.0, min(100.0, 40.0 + (r - need) / need * 60.0))


def resonance_from_returns(
    alt_rets: dict[str, float],
    shock_dir: str,
    *,
    weights: dict[str, float] | None = None,
) -> dict[str, float]:
    if shock_dir not in {DIR_UP, DIR_DOWN}:
        return {"breadth": 0.0, "vw_breadth": 0.0, "majors": 0.0, "n": 0.0, "score": 0.0}
    want = 1 if shock_dir == DIR_UP else -1
    signs: list[tuple[str, int, float]] = []
    for sym, ret in (alt_rets or {}).items():
        s = str(sym).upper()
        if s == BTC:
            continue
        r = _safe(ret)
        if abs(r) < 1e-8:
            continue
        signs.append((s, 1 if r > 0 else -1, max(_safe((weights or {}).get(s, 1.0)), 0.0)))
    n = len(signs)
    if n <= 0:
        return {"breadth": 0.0, "vw_breadth": 0.0, "majors": 0.0, "n": 0.0, "score": 0.0}
    same = sum(1 for _, sg, _ in signs if sg == want)
    breadth = same / n
    w_tot = sum(w for _, _, w in signs) or 1.0
    vw = sum(w for _, sg, w in signs if sg == want) / w_tot
    maj = [sg for s, sg, _ in signs if s in MAJORS]
    majors = (sum(1 for sg in maj if sg == want) / len(maj)) if maj else 0.0
    score = max(0.0, min(100.0, 40.0 * breadth + 40.0 * vw + 20.0 * majors))
    return {
        "breadth": breadth,
        "vw_breadth": vw,
        "majors": majors,
        "n": float(n),
        "score": score,
    }


def pre_shock_direction(btc_ret: float | None, breadth_up: float | None, *, dead: float = 0.002) -> str:
    r = _safe(btc_ret) if btc_ret is not None else 0.0
    if abs(r) < dead:
        return DIR_CHOP
    br = _safe(breadth_up, 0.5) if breadth_up is not None else 0.5
    if r > 0 and br >= 0.55:
        return DIR_UP
    if r < 0 and br <= 0.45:
        return DIR_DOWN
    if r > 0 and br < 0.40:
        return DIR_CHOP
    if r < 0 and br > 0.60:
        return DIR_CHOP
    return DIR_UP if r > 0 else DIR_DOWN


def classify_event(pre_dir: str, shock_dir: str) -> str:
    if shock_dir not in {DIR_UP, DIR_DOWN}:
        return EVT_NONE
    if pre_dir == DIR_CHOP:
        return EVT_NONE
    if shock_dir == DIR_DOWN:
        return EVT_REV_DOWN if pre_dir == DIR_UP else EVT_CONT_DOWN
    return EVT_REV_UP if pre_dir == DIR_DOWN else EVT_CONT_UP


def is_reversal(event: str) -> bool:
    return str(event or "") in {EVT_REV_UP, EVT_REV_DOWN}


def shock_is_clear_reversal(snap: "BtcShockSnapshot | None") -> bool:
    """3m ≥0.5% reverse plus same-side resonance and volume expansion.

    Price-only WATCH / 60s spike is not enough to flatten with-trend or
    change the market lean.
    """
    if snap is None or not enabled():
        return False
    if not is_reversal(getattr(snap, "event", "")):
        return False
    if str(getattr(snap, "level", "") or "") not in {LEVEL_CONFIRMED, LEVEL_EXTREME}:
        return False
    from engine.btc_reversal import grade_sharp_3m

    g = grade_sharp_3m(
        ret_3m=float(getattr(snap, "move_180s", 0.0) or 0.0),
        vol=float(getattr(snap, "volume_ratio", 0.0) or 0.0),
        breadth=float(getattr(snap, "breadth", 0.0) or 0.0),
    )
    return g in {"clear", "strong"}


def shock_direction_of(event: str) -> str:
    e = str(event or "")
    if e.endswith("_UP"):
        return DIR_UP
    if e.endswith("_DOWN"):
        return DIR_DOWN
    return DIR_CHOP


def combine_score(*, price: float, resonance: float, volume: float, sync: float) -> float:
    return max(
        0.0,
        min(
            100.0,
            0.35 * _safe(price) + 0.25 * _safe(resonance) + 0.25 * _safe(volume) + 0.15 * _safe(sync),
        ),
    )


def score_level(score: float) -> str:
    s = _safe(score)
    if s >= 80.0:
        return LEVEL_EXTREME
    if s >= 65.0:
        return LEVEL_CONFIRMED
    if s >= 50.0:
        return LEVEL_WATCH
    return LEVEL_NORMAL


def position_relation(side: str, shock_dir: str) -> str:
    sd = _norm_side(side)
    if sd not in {"LONG", "SHORT"} or shock_dir not in {DIR_UP, DIR_DOWN}:
        return REL_NONE
    if shock_dir == DIR_DOWN:
        return REL_ADVERSE if sd == "LONG" else REL_FAVORABLE
    return REL_ADVERSE if sd == "SHORT" else REL_FAVORABLE


def sync_score(agree_short: float, agree_pre: float) -> float:
    a0 = max(0.0, min(1.0, _safe(agree_short)))
    jump = max(0.0, a0 - max(0.0, min(1.0, _safe(agree_pre))))
    return max(0.0, min(100.0, a0 * 70.0 + jump * 30.0 * 5.0))


@dataclass
class BtcShockSnapshot:
    ts: float = 0.0
    score: float = 0.0
    level: str = LEVEL_NORMAL
    event: str = EVT_NONE
    shock_dir: str = DIR_CHOP
    pre_dir: str = DIR_CHOP
    move_60s: float = 0.0
    move_180s: float = 0.0
    move_300s: float = 0.0
    best_window_s: int = 0
    normalized_move: float = 0.0
    volume_ratio: float = 0.0
    breadth: float = 0.0
    vw_breadth: float = 0.0
    majors: float = 0.0
    cross_sync: float = 0.0
    price_score: float = 0.0
    volume_score: float = 0.0
    resonance_score: float = 0.0
    sync_score: float = 0.0
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def empty_snapshot(ts: float = 0.0, reason: str = "init") -> BtcShockSnapshot:
    return BtcShockSnapshot(ts=float(ts or 0.0), reason=str(reason or ""))


def position_exit_action(
    *,
    side: str,
    current_r: float,
    snap: BtcShockSnapshot,
) -> str:
    """none | tighten_be | reduce_50 | reduce_70 | full_close."""
    if not enabled() or snap is None:
        return "none"
    if not is_reversal(snap.event):
        return "none"
    if position_relation(side, snap.shock_dir) != REL_ADVERSE:
        return "none"
    r = _safe(current_r)
    if snap.level == LEVEL_EXTREME:
        if r > 1.0:
            return "reduce_70"
        if r > 0.5:
            return "reduce_50"
        if r > 0.0:
            return "tighten_be"
        return "full_close"
    if snap.level == LEVEL_CONFIRMED and r > 0.0:
        return "tighten_be"
    return "none"


def blocks_new_open(side: str, snap: BtcShockSnapshot) -> bool:
    if not enabled() or snap is None:
        return False
    if snap.level not in {LEVEL_WATCH, LEVEL_CONFIRMED, LEVEL_EXTREME}:
        return False
    if snap.shock_dir not in {DIR_UP, DIR_DOWN}:
        return False
    return position_relation(side, snap.shock_dir) == REL_ADVERSE


class BtcShockReversalManager:
    _instance: BtcShockReversalManager | None = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self._mu = threading.Lock()
        self._ticks: dict[str, deque[tuple[float, float]]] = defaultdict(lambda: deque(maxlen=240))
        self._btc_abs_180: deque[float] = deque(maxlen=80)
        self._btc_vol: deque[tuple[int, float]] = deque(maxlen=400)
        self._last_btc_vol = 0.0
        self._weights: dict[str, float] = {}
        self._snap = empty_snapshot(time.time(), "init")

    @classmethod
    def get(cls) -> "BtcShockReversalManager":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls._instance = None

    def feed_quote(self, symbol: str, ts: float, price: float, *, weight: float = 0.0) -> None:
        s = str(symbol or "").upper().strip()
        px = _safe(price)
        t = _safe(ts)
        if not s or px <= 0 or t <= 0:
            return
        with self._mu:
            q = self._ticks[s]
            if q and abs(q[-1][0] - t) < 0.2:
                q[-1] = (t, px)
            else:
                q.append((t, px))
            if weight > 0:
                self._weights[s] = float(weight)

    def feed_quotes(self, quotes: dict[str, float], *, ts: float, weights: dict[str, float] | None = None) -> None:
        for sym, px in (quotes or {}).items():
            self.feed_quote(sym, ts, px, weight=_safe((weights or {}).get(str(sym).upper(), 0.0)))

    def feed_btc_bar_volume(self, *, ts: float, volume: float, hour_cn: int) -> None:
        v = _safe(volume)
        if v <= 0:
            return
        with self._mu:
            self._btc_vol.append((int(hour_cn) % 24, v))
            self._last_btc_vol = v

    def snapshot(self) -> BtcShockSnapshot:
        with self._mu:
            s = self._snap
            return BtcShockSnapshot(**asdict(s))

    def evaluate(self, *, ts: float | None = None) -> BtcShockSnapshot:
        with self._mu:
            now = float(ts) if ts is not None else (self._ticks[BTC][-1][0] if self._ticks[BTC] else 0.0)
            btc_ticks = list(self._ticks.get(BTC, ()))
            if len(btc_ticks) < 8:
                self._snap = empty_snapshot(now, "insufficient_btc_ticks")
                return BtcShockSnapshot(**asdict(self._snap))

            moves = {w: window_return(btc_ticks, now=now, window_s=w) for w in WINDOWS_S}
            if all(m is None for m in moves.values()):
                self._snap = empty_snapshot(now, "no_window_return")
                return BtcShockSnapshot(**asdict(self._snap))

            last = btc_ticks[-1][1]
            prev = None
            for ts0, px0 in reversed(btc_ticks[:-1]):
                if now - ts0 >= 150:
                    prev = px0
                    break
            if prev and prev > 0 and last > 0:
                self._btc_abs_180.append(abs(last / prev - 1.0))
            expected = expected_abs_move(self._btc_abs_180)

            best_w, best_m, best_ps = 0, 0.0, 0.0
            for w, m in moves.items():
                if m is None:
                    continue
                sc = price_shock_score(m, expected)
                if sc >= best_ps:
                    best_w, best_m, best_ps = w, m, sc
            shock_dir = DIR_DOWN if best_m < 0 else DIR_UP if best_m > 0 else DIR_CHOP

            hour_vols = [v for h, v in self._btc_vol]
            same_hr = []
            if self._btc_vol:
                last_h = self._btc_vol[-1][0]
                same_hr = [v for h, v in self._btc_vol if h == last_h]
            base = expected_abs_move(same_hr if len(same_hr) >= 6 else hour_vols)
            vol_ratio = (self._last_btc_vol / base) if base > 0 and self._last_btc_vol > 0 else 0.0
            vscore = volume_score(vol_ratio, need=_env_float("V5_BTC_SHOCK_VOL_RATIO", 2.0))

            win = best_w or 180
            alt_short: dict[str, float] = {}
            alt_pre: dict[str, float] = {}
            for sym, ticks in self._ticks.items():
                if sym == BTC:
                    continue
                xs = list(ticks)
                rs = window_return(xs, now=now, window_s=win)
                rp = window_return(xs, now=now, window_s=PRE_WINDOW_S)
                if rs is not None:
                    alt_short[sym] = rs
                if rp is not None:
                    alt_pre[sym] = rp
            reso = resonance_from_returns(alt_short, shock_dir, weights=self._weights)
            pre_btc = window_return(btc_ticks, now=now, window_s=PRE_WINDOW_S)
            pre_up = None
            if alt_pre:
                pre_up = sum(1 for r in alt_pre.values() if r > 0) / len(alt_pre)
            pre_dir = pre_shock_direction(pre_btc, pre_up)
            event = classify_event(pre_dir, shock_dir)

            agree_s = reso["breadth"]
            if alt_pre and pre_btc is not None:
                want_pre = 1 if pre_btc > 0 else -1
                n = 0
                same = 0
                for r in alt_pre.values():
                    if abs(r) < 1e-8:
                        continue
                    n += 1
                    if (1 if r > 0 else -1) == want_pre:
                        same += 1
                agree_p = same / n if n else 0.0
            else:
                agree_p = 0.5
            sscore = sync_score(agree_s, agree_p)
            score = combine_score(
                price=best_ps, resonance=reso["score"], volume=vscore, sync=sscore,
            )
            need_b = _env_float("V5_BTC_SHOCK_BREADTH", 0.70)
            need_v = _env_float("V5_BTC_SHOCK_VOL_RATIO", 2.0)
            if event.startswith("SHOCK_REVERSAL"):
                if reso["breadth"] < need_b or reso["vw_breadth"] < need_b:
                    if score >= 65.0:
                        score = min(score, 64.0)
                if vol_ratio + 1e-12 < need_v and score >= 65.0:
                    score = min(score, 64.0)
            level = score_level(score)
            self._snap = BtcShockSnapshot(
                ts=now,
                score=round(score, 2),
                level=level,
                event=event if best_ps > 0 else EVT_NONE,
                shock_dir=shock_dir,
                pre_dir=pre_dir,
                move_60s=round(_safe(moves.get(60) or 0.0) * 100.0, 4),
                move_180s=round(_safe(moves.get(180) or 0.0) * 100.0, 4),
                move_300s=round(_safe(moves.get(300) or 0.0) * 100.0, 4),
                best_window_s=int(best_w),
                normalized_move=round(move_sigma(best_m, expected), 3),
                volume_ratio=round(vol_ratio, 3),
                breadth=round(reso["breadth"], 4),
                vw_breadth=round(reso["vw_breadth"], 4),
                majors=round(reso["majors"], 4),
                cross_sync=round(sscore / 100.0, 4),
                price_score=round(best_ps, 2),
                volume_score=round(vscore, 2),
                resonance_score=round(reso["score"], 2),
                sync_score=round(sscore, 2),
                reason=f"{event}|{level}|w={best_w}",
            )
            if best_ps <= 0:
                self._snap.event = EVT_NONE
                self._snap.reason = "no_price_shock"
            return BtcShockSnapshot(**asdict(self._snap))
