"""BTC 1h structure clock for P0.

Major: consecutive hourly closes in the last 24h.
Small: persistent hourly direction inside 4h.
Chop: 3m bars inside 4h keep reversing.
Reversal: last 1h breaks the 24h trend line with expanding volume.

Does not grant TREND entry.
"""
from __future__ import annotations

from dataclasses import dataclass

from engine.orthogonal.constants import env_float, env_int

HOUR_MS = 3_600_000
BAR_3M_MS = 180_000
BARS_3M_4H = 80


@dataclass(frozen=True)
class H1Bar:
    ts_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


@dataclass(frozen=True)
class H1Clock:
    major: str = "NONE"
    small: str = "NONE"
    chop_4h: bool = False
    h1_streak: int = 0
    break_24h: str = "NONE"
    vol_expand: bool = False
    vol_ratio: float = 0.0
    line_px: float = 0.0
    n_h1: int = 0
    last_ret: float = 0.0


def _side_close(prev: float, close: float) -> str:
    if prev <= 0.0 or close <= 0.0:
        return "NONE"
    if close > prev:
        return "UP"
    if close < prev:
        return "DOWN"
    return "NONE"


def _ending_streak(sides: list[str]) -> tuple[str, int]:
    if not sides:
        return "NONE", 0
    last = str(sides[-1] or "NONE")
    if last not in {"UP", "DOWN"}:
        return "NONE", 0
    n = 0
    for s in reversed(sides):
        if s != last:
            break
        n += 1
    return last, n


def resample_h1(ohlcv: list[tuple[int, float, float, float, float, float]]) -> list[H1Bar]:
    """Completed 1h bars from 3m (ts, o, h, l, c, v). Drops the forming hour."""
    buckets: dict[int, list[tuple[float, float, float, float, float]]] = {}
    order: list[int] = []
    for ts, o, h, lo, c, v in ohlcv:
        t = int(ts or 0)
        if t <= 0 or float(c or 0.0) <= 0.0:
            continue
        key = (t // HOUR_MS) * HOUR_MS
        row = (float(o), float(h), float(lo), float(c), float(v or 0.0))
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(row)
    if len(order) < 2:
        return []
    out: list[H1Bar] = []
    for key in order[:-1]:
        rows = buckets.get(key) or []
        if not rows:
            continue
        o0 = rows[0][0]
        hi = max(r[1] for r in rows)
        lo = min(r[2] for r in rows)
        c0 = rows[-1][3]
        vol = sum(r[4] for r in rows)
        if o0 > 0 and c0 > 0:
            out.append(H1Bar(ts_ms=key, open=o0, high=hi, low=lo, close=c0, volume=vol))
    return out


def _trend_line(hours: list[H1Bar], side: str) -> float:
    """Project the 24h hour-line one bar forward. Last close beyond it is a break."""
    if len(hours) < 5:
        return 0.0
    body = hours[:-1]
    n = len(body)
    if side == "DOWN":
        i_hi = max(range(n), key=lambda i: body[i].high)
        y0, y1 = body[i_hi].high, body[-1].high
        if y1 >= y0 or y0 <= 0:
            return 0.0
        span = max(1, n - 1 - i_hi)
        return y1 + (y1 - y0) / span
    if side == "UP":
        i_lo = min(range(n), key=lambda i: body[i].low)
        y0, y1 = body[i_lo].low, body[-1].low
        if y1 <= y0 or y0 <= 0:
            return 0.0
        span = max(1, n - 1 - i_lo)
        return y1 + (y1 - y0) / span
    return 0.0


def _vol_ratio(hours: list[H1Bar]) -> float:
    if len(hours) < 6:
        return 0.0
    last = float(hours[-1].volume or 0.0)
    prior = sorted(float(h.volume or 0.0) for h in hours[-13:-1] if float(h.volume or 0.0) > 0)
    if not prior or last <= 0:
        return 0.0
    mid = prior[len(prior) // 2]
    if mid <= 0:
        return 0.0
    return last / mid


def _chop_3m(ohlcv_3m: list[tuple[int, float, float, float, float, float]]) -> bool:
    """4h of 3m bars reversing: not a one-way grind."""
    xs = [float(r[4]) for r in ohlcv_3m[-BARS_3M_4H:] if float(r[4] or 0.0) > 0]
    if len(xs) < 24:
        return False
    flips = 0
    path = 0.0
    for i in range(1, len(xs)):
        d = xs[i] - xs[i - 1]
        path += abs(d)
        if i >= 2:
            d0 = xs[i - 1] - xs[i - 2]
            if d0 * d < 0:
                flips += 1
    net = abs(xs[-1] - xs[0])
    if path <= 0:
        return False
    need_flips = env_int("V5_P0_CHOP_3M_FLIPS", 18)
    max_net = env_float("V5_P0_CHOP_NET_FRAC", 0.28)
    return flips >= need_flips and (net / path) <= max_net


def clock_from_bars(
    hours: list[H1Bar],
    *,
    ohlcv_3m: list[tuple[int, float, float, float, float, float]] | None = None,
) -> H1Clock:
    major_need = max(3, env_int("V5_P0_H1_MAJOR_STREAK", 8))
    small_need = max(2, env_int("V5_P0_H1_SMALL_STREAK", 3))
    vol_need = env_float("V5_P0_H1_VOL_EXPAND", 1.30)
    last24 = hours[-24:] if len(hours) >= 2 else hours
    sides: list[str] = []
    for i, bar in enumerate(last24):
        prev = last24[i - 1].close if i > 0 else bar.open
        sides.append(_side_close(prev, bar.close))
    streak_side, streak_n = _ending_streak(sides)
    major = streak_side if streak_n >= major_need else "NONE"
    last4 = sides[-4:] if len(sides) >= 2 else sides
    small_side, small_n = _ending_streak(last4)
    small = small_side if small_n >= small_need else "NONE"
    vr = _vol_ratio(hours)
    vol_ok = vr >= vol_need
    line = 0.0
    brk = "NONE"
    if last24 and streak_side in {"UP", "DOWN"}:
        line = _trend_line(last24, streak_side)
        last_c = float(last24[-1].close or 0.0)
        if streak_side == "DOWN" and line > 0 and last_c > line:
            brk = "UP"
        elif streak_side == "UP" and line > 0 and last_c < line:
            brk = "DOWN"
    elif last24:
        # Breaking the 24h line of the *prior* major even if streak already died.
        down_line = _trend_line(last24, "DOWN")
        up_line = _trend_line(last24, "UP")
        last_c = float(last24[-1].close or 0.0)
        if down_line > 0 and last_c > down_line:
            brk = "UP"
        elif up_line > 0 and last_c < up_line:
            brk = "DOWN"
    chop = _chop_3m(ohlcv_3m or [])
    last_ret = 0.0
    if len(last24) >= 2 and float(last24[-2].close or 0.0) > 0.0:
        last_ret = float(last24[-1].close or 0.0) / float(last24[-2].close) - 1.0
    return H1Clock(
        major=major,
        small=small,
        chop_4h=bool(chop),
        h1_streak=int(streak_n),
        break_24h=brk,
        vol_expand=vol_ok,
        vol_ratio=round(vr, 4),
        line_px=float(line or 0.0),
        n_h1=len(hours),
        last_ret=round(float(last_ret), 6),
    )


def snapshot_from_observer() -> H1Clock:
    try:
        from engine.live.btc_observer import recent_ohlcv
        rows = recent_ohlcv(500)
    except Exception:
        return H1Clock()
    hours = resample_h1(rows)
    return clock_from_bars(hours, ohlcv_3m=rows)
