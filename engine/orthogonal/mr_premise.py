"""P0 MR premise gate. Defense only.

P0 OFF proves hourly_direction = NONE.
It does not prove market_regime = TRUE_RANGE.

3m/15m may close reverse MR early. They never grant TREND.
The closed MP program stays disconnected from live.
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass

from engine.orthogonal.constants import env_float, env_int, env_truthy

STATUS_VALID = "VALID"
STATUS_UNPROVEN = "UNPROVEN"
STATUS_WEAK = "WEAK"
STATUS_BROKEN = "BROKEN"
STATUS_UNKNOWN = "UNKNOWN"
PERM_ALLOW = "ALLOW"
PERM_DENY = "DENY"
POLICY_NONE = "NONE"
POLICY_HEMOSTASIS = "CONSERVATIVE_HEMOSTASIS"
WINDOW_TICKER_24H = "BINANCE_TICKER_24H"
WINDOW_BTC_4H = "BTC_RET_4H"
WINDOW_CHOP_3M_4H = "3M_FLIPS_IN_4H"
WINDOW_RAIL_3M = "BTC_3M_4H_RAILS"
WINDOW_M15 = "BTC_15M_FROM_3M"

BARS_3M_4H = 80
BARS_3M_15M = 5


def premise_enabled() -> bool:
    return env_truthy("V5_P0_MR_PREMISE", "1")


@dataclass(frozen=True)
class PremiseSnapshot:
    status: str = STATUS_UNKNOWN
    witnesses: tuple[str, ...] = ()
    reason: str = "UNTICKED"
    lean: str = "NONE"
    grants_trend_entry: bool = False
    close_policy: str = POLICY_NONE
    windows: tuple[str, ...] = ()
    judgment_verified: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def _empty(status: str, reason: str) -> PremiseSnapshot:
    return PremiseSnapshot(status=status, reason=str(reason or status))


def _share(n_up: int, n_down: int, n_valid: int) -> tuple[str, float]:
    n = int(n_valid or 0)
    if n <= 0:
        return "NONE", 0.0
    if int(n_down) >= int(n_up):
        return "DOWN", float(n_down) / float(n)
    return "UP", float(n_up) / float(n)


def _ret_side(ret: float, min_r: float) -> str:
    r = float(ret or 0.0)
    if r <= -min_r:
        return "DOWN"
    if r >= min_r:
        return "UP"
    return "NONE"


def _mid_ok(side: str, median_ret: float, median_min: float) -> bool:
    mid = float(median_ret or 0.0)
    if side == "DOWN":
        return mid <= -median_min
    if side == "UP":
        return mid >= median_min
    return False


def _box(
    rows: list[tuple[int, float, float, float, float, float]],
) -> tuple[float, float]:
    highs = [float(r[2] or 0.0) for r in rows if float(r[2] or 0.0) > 0.0]
    lows = [float(r[3] or 0.0) for r in rows if float(r[3] or 0.0) > 0.0]
    if not highs or not lows:
        return 0.0, 0.0
    return max(highs), min(lows)


def _boundary_walk(
    rows: list[tuple[int, float, float, float, float, float]],
    *,
    move_min: float,
) -> str:
    """Both 4H rails migrated the same way vs the prior 4H window."""
    if len(rows) < BARS_3M_4H * 2:
        return ""
    old_h, old_l = _box(rows[-BARS_3M_4H * 2 : -BARS_3M_4H])
    new_h, new_l = _box(rows[-BARS_3M_4H:])
    if old_h <= 0 or old_l <= 0 or new_h <= 0 or new_l <= 0:
        return ""
    up = (new_h / old_h - 1.0) >= move_min and (new_l / old_l - 1.0) >= move_min
    down = (1.0 - new_h / old_h) >= move_min and (1.0 - new_l / old_l) >= move_min
    if up and not down:
        return "BOUNDARY_WALK_UP"
    if down and not up:
        return "BOUNDARY_WALK_DOWN"
    return ""


def _along_rail(
    rows: list[tuple[int, float, float, float, float, float]],
    *,
    need: int = 12,
    look: int = 20,
    outer: float = 0.20,
) -> str:
    if len(rows) < BARS_3M_4H:
        return ""
    h4, l4 = _box(rows[-BARS_3M_4H:])
    span = h4 - l4
    if h4 <= 0 or l4 <= 0 or span <= 0:
        return ""
    closes = [float(r[4] or 0.0) for r in rows[-look:] if float(r[4] or 0.0) > 0.0]
    if len(closes) < look:
        return ""
    hi_band = h4 - span * outer
    lo_band = l4 + span * outer
    n_hi = sum(1 for c in closes if c >= hi_band)
    n_lo = sum(1 for c in closes if c <= lo_band)
    if n_hi >= need and n_hi > n_lo:
        return "ALONG_RAIL_UP"
    if n_lo >= need and n_lo > n_hi:
        return "ALONG_RAIL_DOWN"
    return ""


def _failed_reclaim(
    rows: list[tuple[int, float, float, float, float, float]],
) -> str:
    """Broke the prior 4H rail and the last 20 3m closes never took the mid back."""
    if len(rows) < BARS_3M_4H:
        return ""
    prior = rows[-BARS_3M_4H:-20] if len(rows) >= BARS_3M_4H else rows[:-20]
    later = rows[-20:]
    if len(prior) < 24 or len(later) < 16:
        return ""
    h_prev, l_prev = _box(prior)
    if h_prev <= 0 or l_prev <= 0 or h_prev <= l_prev:
        return ""
    mid = 0.5 * (h_prev + l_prev)
    closes = [float(r[4] or 0.0) for r in later if float(r[4] or 0.0) > 0.0]
    if len(closes) < 16:
        return ""
    broke_hi = any(c > h_prev for c in closes)
    broke_lo = any(c < l_prev for c in closes)
    if broke_hi and min(closes) > mid:
        return "FAILED_RECLAIM_UP"
    if broke_lo and max(closes) < mid:
        return "FAILED_RECLAIM_DOWN"
    return ""


def _m15_grind(
    rows: list[tuple[int, float, float, float, float, float]],
    *,
    net_min: float,
) -> str:
    """Last hour of 15m closes keep printing the same way. Not a TREND grant."""
    closes = [float(r[4] or 0.0) for r in rows if float(r[4] or 0.0) > 0.0]
    if len(closes) < BARS_3M_15M * 4:
        return ""
    m15 = closes[-(BARS_3M_15M * 4) :]
    buckets = [m15[i + BARS_3M_15M - 1] for i in range(0, len(m15), BARS_3M_15M)]
    if len(buckets) < 4:
        return ""
    rets: list[float] = []
    for i in range(1, len(buckets)):
        prev = buckets[i - 1]
        if prev <= 0:
            return ""
        rets.append(buckets[i] / prev - 1.0)
    if len(rets) < 3:
        return ""
    if all(r > 0 for r in rets) and abs(buckets[-1] / buckets[0] - 1.0) >= net_min:
        return "M15_GRIND_UP"
    if all(r < 0 for r in rets) and abs(1.0 - buckets[-1] / buckets[0]) >= net_min:
        return "M15_GRIND_DOWN"
    return ""


def _hour_side(rows: list | None) -> str:
    net = _window_net(rows, env_int("V5_ENGINE_HOUR_BARS", 20))
    if net is None:
        return "NONE"
    return _ret_side(net, env_float("V5_P0_MR_M15_NET", 0.004))


def _lean_from(witnesses: list[str], btc4: str = "", hour: str = "") -> str:
    """Last hour of closed 3m first, then 3m/15m witnesses, then BTC 4h.

    BOUNDARY_WALK compares two 4h boxes, so it lags a reversal by hours.
    The 24h tape never picks the side.
    """
    if hour in {"UP", "DOWN"}:
        return hour
    names = [str(w or "") for w in (witnesses or [])]
    short = [w for w in names if not w.startswith("PROPAGATION_")]
    up = sum(1 for w in short if w.endswith("_UP"))
    down = sum(1 for w in short if w.endswith("_DOWN"))
    if up > down:
        return "UP"
    if down > up:
        return "DOWN"
    if btc4 in {"UP", "DOWN"}:
        return btc4
    return "NONE"


def classify_mr_premise(
    *,
    fresh: bool,
    n_valid: int,
    n_up: int = 0,
    n_down: int = 0,
    median_ret: float = 0.0,
    chop_4h: bool = False,
    h1_major: str = "NONE",
    h1_small: str = "NONE",
    btc_ret_24h: float = 0.0,
    btc_ret_4h: float = 0.0,
    ohlcv_3m: list[tuple[int, float, float, float, float, float]] | None = None,
) -> PremiseSnapshot:
    """UNPROVEN / VALID / WEAK / BROKEN / UNKNOWN. Never GRANT_TREND_ENTRY.

    Absence of BROKEN is UNPROVEN, not VALID.
    24h ticker breadth alone is not enough to prove both MR sides are dead.
    """
    if not premise_enabled():
        return _empty(STATUS_UNPROVEN, "PREMISE_GATE_OFF")
    min_valid = max(1, env_int("V5_P0_GUARD_MIN_VALID", 16))
    if not fresh or int(n_valid or 0) < min_valid:
        return _empty(
            STATUS_UNKNOWN,
            f"DATA_NOT_FRESH(valid={int(n_valid or 0)}<{min_valid},fresh={bool(fresh)})",
        )

    on_share = env_float("V5_P0_GUARD_ON_SHARE", 0.70)
    median_min = env_float("V5_P0_GUARD_MEDIAN_MIN", 0.004)
    ret4_min = env_float("V5_P0_MR_4H_RET_MIN", 0.004)
    walk_min = env_float("V5_P0_MR_BOUNDARY_MOVE", 0.004)
    m15_min = env_float("V5_P0_MR_M15_NET", 0.004)

    side, share = _share(int(n_up or 0), int(n_down or 0), int(n_valid or 0))
    btc4 = _ret_side(btc_ret_4h, ret4_min)
    witnesses: list[str] = []
    windows: list[str] = []
    strong = False

    hourly = str(h1_major or "NONE")
    if hourly not in {"UP", "DOWN"}:
        hourly = str(h1_small or "NONE")
    # A one-sided 24h tape weakens the MR premise. It is a witness, not the lean.
    prop_24 = (
        bool(chop_4h)
        and side in {"UP", "DOWN"}
        and share >= on_share
        and _mid_ok(side, median_ret, median_min)
    )
    if prop_24:
        witnesses.append(f"PROPAGATION_24H_{side}")
        windows.extend((WINDOW_CHOP_3M_4H, WINDOW_TICKER_24H))
        if btc4 == side:
            witnesses.append(f"PROPAGATION_4H_{side}")
            windows.append(WINDOW_BTC_4H)
            strong = True

    rows = _contiguous_tail(list(ohlcv_3m or []))
    walk = _boundary_walk(rows, move_min=walk_min)
    if walk:
        witnesses.append(walk)
        windows.append(WINDOW_RAIL_3M)
    along = _along_rail(rows)
    if along:
        witnesses.append(along)
        windows.append(WINDOW_RAIL_3M)
    reclaim = _failed_reclaim(rows)
    if reclaim:
        witnesses.append(reclaim)
        windows.append(WINDOW_RAIL_3M)
    grind = _m15_grind(rows, net_min=m15_min)
    if grind:
        witnesses.append(grind)
        windows.append(WINDOW_M15)

    if walk and along:
        strong = True
    if walk and reclaim:
        strong = True
    if along and reclaim:
        strong = True

    lean = _lean_from(witnesses, btc4, _hour_side(rows))
    n = len(witnesses)
    uniq_win = tuple(dict.fromkeys(windows))
    if strong or n >= 2:
        return PremiseSnapshot(
            status=STATUS_BROKEN,
            witnesses=tuple(witnesses),
            reason="MR_PREMISE_BROKEN(" + ",".join(witnesses) + ")",
            lean=lean,
            close_policy=POLICY_HEMOSTASIS,
            windows=uniq_win,
        )
    if n == 1:
        return PremiseSnapshot(
            status=STATUS_WEAK,
            witnesses=tuple(witnesses),
            reason="MR_PREMISE_WEAK(" + ",".join(witnesses) + ")",
            lean=lean,
            windows=uniq_win,
        )
    if bool(chop_4h) and share < on_share:
        return PremiseSnapshot(
            status=STATUS_VALID,
            reason="MR_PREMISE_VALID(CHOP_AND_MIXED_BOOK)",
            windows=(WINDOW_CHOP_3M_4H, WINDOW_TICKER_24H),
        )
    return PremiseSnapshot(
        status=STATUS_UNPROVEN,
        reason="MR_PREMISE_UNPROVEN(NO_POSITIVE_RANGE)",
        windows=(WINDOW_TICKER_24H,),
    )


def stalled_impulse_side(btc_ret_24h: float, btc_ret_4h: float) -> str:
    """DOWN or UP when that 24h impulse is no longer extending on 4h.

    A flat or opposite 4h bar after a large 24h move is not permission to
    keep opening the old side. Empty means the impulse is still running,
    or there was no impulse.
    """
    impulse = env_float("V5_P0_IMPULSE_24H_MIN", 0.015)
    extend = env_float("V5_P0_MR_4H_RET_MIN", 0.004)
    r24 = float(btc_ret_24h or 0.0)
    r4 = float(btc_ret_4h or 0.0)
    if r24 <= -impulse and r4 > -extend:
        return "DOWN"
    if r24 >= impulse and r4 < extend:
        return "UP"
    return ""


@dataclass(frozen=True)
class ImpulseEngine:
    """Post-impulse engine judgment.

    4H_REVERSAL: the move has stopped. There is no trend. The book is the
    4H reversal engine, and the old side must not keep opening.
    NEW_TREND: the move has already turned, or a real reversal is underway.
    That new side is the trend. A 0.15% wiggle is not this.
    """

    mode: str = ""
    stalled_side: str = ""
    trend_side: str = ""


def _impulse_side_24h(btc_ret_24h: float) -> str:
    """Which fast move is on the board. Not the stop or reversal clock."""
    impulse = env_float("V5_P0_IMPULSE_24H_MIN", 0.015)
    r24 = float(btc_ret_24h or 0.0)
    if r24 <= -impulse:
        return "DOWN"
    if r24 >= impulse:
        return "UP"
    return ""


def _contiguous_tail(rows: list | None) -> list[tuple]:
    """Trailing run of 3m bars with no time gap.

    A REST timeout can leave a stale parquet history glued to fresh live bars.
    Bars before the gap are another session and must not form 4h rails.
    Rows without epoch-ms timestamps are returned as-is.
    """
    bars = list(rows or [])
    if len(bars) < 2:
        return bars
    try:
        ts = [int(r[0] or 0) for r in bars]
    except (TypeError, ValueError, IndexError):
        return bars
    if ts[-1] < 10**12:
        return bars
    start = len(bars) - 1
    while start > 0 and 0 < ts[start] - ts[start - 1] <= 3 * 180_000:
        start -= 1
    return bars[start:]


def _completed_3m(rows: list | None) -> list[tuple]:
    """Closed 3m bars only. The live series is already closed; drop a bar only
    when its open time is still the current 3-minute bucket.
    """
    bars = [r for r in _contiguous_tail(rows) if r and float(r[4] or 0.0) > 0.0]
    if not bars:
        return bars
    bucket = (int(time.time() * 1000) // 180_000) * 180_000
    try:
        last_ts = int(bars[-1][0] or 0)
    except (TypeError, ValueError):
        last_ts = 0
    if last_ts >= bucket:
        bars = bars[:-1]
    return bars


def sharp_3m_reversal_side(rows: list | None) -> str:
    """UP or DOWN when 2 or 3 consecutive 3m bars move 0.5% with rising volume.

    The move is from the first bar's open to the last bar's close. Volume must
    rise on every bar in that run. One bar, or a 0.5% move without expanding
    volume, is not a reversal.
    """
    bars = _completed_3m(rows)
    need = env_float("V5_ENGINE_REVERSAL_3M_RET", 0.005)
    for n in (3, 2):
        if len(bars) < n:
            continue
        window = bars[-n:]
        start = float(window[0][1] or 0.0)
        end = float(window[-1][4] or 0.0)
        if start <= 0.0 or end <= 0.0:
            continue
        ret = end / start - 1.0
        closes = [float(b[4]) for b in window]
        vols = [float(b[5] or 0.0) for b in window]
        rising = all(closes[i] > closes[i - 1] for i in range(1, n))
        falling = all(closes[i] < closes[i - 1] for i in range(1, n))
        vol_up = all(vols[i] > vols[i - 1] > 0.0 for i in range(1, n))
        if not vol_up:
            continue
        if rising and ret + 1e-12 >= need:
            return "UP"
        if falling and ret - 1e-12 <= -need:
            return "DOWN"
    return ""


def _window_net(rows: list | None, n: int) -> float | None:
    bars = _completed_3m(rows)
    if n <= 1 or len(bars) < n:
        return None
    closes = [float(b[4] or 0.0) for b in bars[-n:]]
    if closes[0] <= 0.0 or closes[-1] <= 0.0:
        return None
    return closes[-1] / closes[0] - 1.0


def _stop_windows(rows: list | None) -> tuple[list, list] | None:
    bars = _completed_3m(rows)
    stop_n = max(2, env_int("V5_ENGINE_STOP_BARS", 20))
    look_n = max(stop_n + 2, env_int("V5_ENGINE_STOP_LOOKBACK", BARS_3M_4H))
    if len(bars) < stop_n + 2:
        return None
    recent = bars[-stop_n:]
    prior = bars[-look_n:-stop_n]
    if not prior:
        return None
    return prior, recent


def impulse_still_printing(rows: list | None, side: str) -> bool:
    """The fast move is still extending on closed 3m bars.

    It is still printing while the last hour makes a new extreme beyond the
    prior 4h of bars, or the hour net is still the old way by the 15m-grind
    threshold. A pause between new lows is not a stop. The 24h return names
    which fast move existed; it does not keep that side alive.
    """
    if side not in {"UP", "DOWN"}:
        return False
    win = _stop_windows(rows)
    if win is None:
        return False
    prior, recent = win
    need = env_float("V5_P0_MR_M15_NET", 0.004)
    c0 = float(recent[0][4] or 0.0)
    c1 = float(recent[-1][4] or 0.0)
    net = (c1 / c0 - 1.0) if c0 > 0.0 and c1 > 0.0 else 0.0
    if side == "DOWN":
        lo_prior = min(float(b[3] or 0.0) for b in prior)
        lo_recent = min(float(b[3] or 0.0) for b in recent)
        return lo_recent < lo_prior or net <= -need
    hi_prior = max(float(b[2] or 0.0) for b in prior)
    hi_recent = max(float(b[2] or 0.0) for b in recent)
    return hi_recent > hi_prior or net >= need


def stabilized_after_impulse(rows: list | None, side: str) -> bool:
    """The last hour of 3m bars made no new extreme and is not still grinding.

    That is the stop (止稳). The 4h candle and the 24h return are not inputs.
    """
    if side not in {"UP", "DOWN"}:
        return False
    if _stop_windows(rows) is None:
        return False
    return not impulse_still_printing(rows, side)


def hour_against_impulse(rows: list | None, side: str) -> bool:
    """The last hour of closed 3m bars has moved against the fast move.

    Bucket signs are not required. A choppy rally still counts once the hour
    net clears the same threshold as a clean 15m grind. This is not the 4h
    candle and not the 24h return.
    """
    if side not in {"UP", "DOWN"}:
        return False
    net = _window_net(rows, env_int("V5_ENGINE_HOUR_BARS", 20))
    if net is None:
        return False
    need = env_float("V5_P0_MR_M15_NET", 0.004)
    if side == "DOWN":
        return net >= need
    return net <= -need


def judge_impulse_engine(
    btc_ret_24h: float,
    btc_ret_4h: float = 0.0,
    *,
    ohlcv_3m: list | None = None,
    **_ignored: object,
) -> ImpulseEngine:
    """Engine after a fast move. The 4h candle is not an input.

    Stabilized chop becomes 4H reversal with no directional bias.
    Two or three 3m bars moving 0.5% the other way, with volume expanding
    on each bar, become the new trend immediately.
    """
    del btc_ret_4h, _ignored
    side = _impulse_side_24h(btc_ret_24h)
    if not side:
        return ImpulseEngine()
    new_side = "UP" if side == "DOWN" else "DOWN"
    if sharp_3m_reversal_side(ohlcv_3m) == new_side:
        return ImpulseEngine(mode="NEW_TREND", stalled_side=side, trend_side=new_side)
    if stabilized_after_impulse(ohlcv_3m, side):
        return ImpulseEngine(mode="4H_REVERSAL", stalled_side=side, trend_side="")
    # The hour can already have turned while the last few bars give a little back.
    # That giveback must not restore the old side from the 24h sign.
    if hour_against_impulse(ohlcv_3m, side):
        return ImpulseEngine(mode="4H_REVERSAL", stalled_side=side, trend_side="")
    # A full hour of 15m prints against the fast move is the same stop.
    grind = _m15_grind(list(ohlcv_3m or []), net_min=env_float("V5_P0_MR_M15_NET", 0.004))
    if side == "DOWN" and grind == "M15_GRIND_UP":
        return ImpulseEngine(mode="4H_REVERSAL", stalled_side="DOWN", trend_side="")
    if side == "UP" and grind == "M15_GRIND_DOWN":
        return ImpulseEngine(mode="4H_REVERSAL", stalled_side="UP", trend_side="")
    return ImpulseEngine()


def mr_permissions(
    *,
    guard_state: str,
    premise: PremiseSnapshot,
) -> tuple[str, str, str, str]:
    """mr_long, mr_short, trend_long, trend_short. TREND stays DENY.

    Hemostasis closes reverse-range inventory. It is not a proof that the
    with-lean MR side is invalid. BROKEN+DOWN therefore allows SHORT the
    same way WEAK+DOWN does. Lean NONE still fail-closes both.
    """
    trend_l = trend_s = PERM_DENY
    st = str(guard_state or "")
    prem = str(premise.status or STATUS_UNKNOWN)
    lean = str(premise.lean or "NONE")
    if st in {"TRANSITION_LOCK", "STALE"}:
        return PERM_DENY, PERM_DENY, trend_l, trend_s
    if prem == STATUS_UNKNOWN:
        return PERM_DENY, PERM_DENY, trend_l, trend_s
    if prem == STATUS_BROKEN:
        if lean == "UP":
            return PERM_ALLOW, PERM_DENY, trend_l, trend_s
        if lean == "DOWN":
            return PERM_DENY, PERM_ALLOW, trend_l, trend_s
        return PERM_DENY, PERM_DENY, trend_l, trend_s
    if st == "DIRECTIONAL_UP":
        return PERM_ALLOW, PERM_DENY, trend_l, trend_s
    if st == "DIRECTIONAL_DOWN":
        return PERM_DENY, PERM_ALLOW, trend_l, trend_s
    # OFF + WEAK is not true-range. A 3m/15m or BTC 4h lean denies the
    # counter-lean MR side. A 24h-only witness has lean NONE and denies neither.
    if prem == STATUS_WEAK:
        if lean == "UP":
            return PERM_ALLOW, PERM_DENY, trend_l, trend_s
        if lean == "DOWN":
            return PERM_DENY, PERM_ALLOW, trend_l, trend_s
    return PERM_ALLOW, PERM_ALLOW, trend_l, trend_s

