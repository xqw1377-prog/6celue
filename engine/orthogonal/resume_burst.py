"""With-trend entry after a finished counter-bar, only if volume burst.

Higher-timeframe UP resumes LONG. DOWN resumes SHORT. The counter bar
itself does not open. 3m, 15m and 30m volume must all expand together.
This does not grant TREND and does not relax ordinary shrink-volume MR.
"""
from __future__ import annotations

BURST_3M = 2.0
BURST_15M = 1.5
BURST_30M = 1.3
_MIN_BARS = 30


def _median(xs: list[float]) -> float:
    ys = sorted(float(x) for x in xs if float(x) > 0)
    n = len(ys)
    if n <= 0:
        return 0.0
    if n % 2:
        return ys[n // 2]
    return 0.5 * (ys[n // 2 - 1] + ys[n // 2])


def volume_burst(vols: list[float]) -> bool:
    xs = [float(v) for v in (vols or [])]
    if len(xs) < _MIN_BARS:
        return False
    base = _median(xs[-_MIN_BARS:-10])
    prev15 = sum(xs[-10:-5])
    prev30 = sum(xs[-20:-10])
    if base <= 0 or prev15 <= 0 or prev30 <= 0:
        return False
    r3 = xs[-1] / base
    r15 = sum(xs[-5:]) / prev15
    r30 = sum(xs[-10:]) / prev30
    return r3 + 1e-12 >= BURST_3M and r15 + 1e-12 >= BURST_15M and r30 + 1e-12 >= BURST_30M


def resume_side(
    bias: str,
    prev_up: bool | None,
    this_up: bool | None,
    vols: list[float],
) -> str:
    """LONG, SHORT, or empty. Empty means the shrink-volume path is unchanged."""
    if prev_up is None or this_up is None or not volume_burst(vols):
        return ""
    b = str(bias or "").upper()
    if b == "UP" and (not prev_up) and this_up:
        return "LONG"
    if b == "DOWN" and prev_up and (not this_up):
        return "SHORT"
    return ""
