"""P4 structural events. As-of 15m only; no scores, no Arm."""
from __future__ import annotations

from statistics import median
from typing import Any

SWING_LEFT = 2
SWING_RIGHT = 2
DECAY_LEGS = 3
RETEST_MIN_TESTS = 3
RETEST_CLUSTER_ATR = 0.25
FAILED_RECLAIM_LOCAL = 8
FAILED_RECLAIM_SEAL = 4
COMPRESSION_FAST = 8
COMPRESSION_SLOW = 24
COMPRESSION_RATIO = 0.45
VWAP_BARS = 20
BREAK_BUFFER_ATR = 0.15
ATR_BARS = 14
PIN_ATR = 0.30

FAMILIES = ("DECAY", "RETEST", "FAILED_RECLAIM", "COMPRESSION")


def _tr(bars: list[dict], i: int) -> float:
    high = float(bars[i]["high"])
    low = float(bars[i]["low"])
    if i == 0:
        return max(high - low, 0.0)
    prev = float(bars[i - 1]["close"])
    return max(high - low, abs(high - prev), abs(low - prev))


def atr(bars: list[dict], n: int = ATR_BARS) -> float:
    if len(bars) < 2:
        return 0.0
    start = max(1, len(bars) - n)
    vals = [_tr(bars, i) for i in range(start, len(bars))]
    return sum(vals) / len(vals) if vals else 0.0


def rolling_vwap(bars: list[dict], n: int = VWAP_BARS) -> float | None:
    if len(bars) < n:
        return None
    chunk = bars[-n:]
    den = sum(float(b["volume"]) for b in chunk)
    if den <= 0:
        return None
    num = sum(((float(b["high"]) + float(b["low"]) + float(b["close"])) / 3.0) * float(b["volume"]) for b in chunk)
    return num / den


def confirmed_swings(bars: list[dict], kind: str) -> list[dict[str, Any]]:
    n = len(bars)
    out: list[dict[str, Any]] = []
    if n < SWING_LEFT + SWING_RIGHT + 1:
        return out
    for i in range(SWING_LEFT, n - SWING_RIGHT):
        window = bars[i - SWING_LEFT : i + SWING_RIGHT + 1]
        if kind == "high":
            px = float(bars[i]["high"])
            extreme = max(float(b["high"]) for b in window)
            unique = sum(1 for b in window if float(b["high"]) == px) == 1
        else:
            px = float(bars[i]["low"])
            extreme = min(float(b["low"]) for b in window)
            unique = sum(1 for b in window if float(b["low"]) == px) == 1
        if px != extreme or not unique:
            continue
        out.append({
            "index": i,
            "price": px,
            "confirm_ms": int(bars[i + SWING_RIGHT]["available_at_ms"]),
            "volume": float(bars[i]["volume"]),
        })
    return out


def _vol_sum(bars: list[dict], a: int, b: int) -> float:
    return sum(float(x["volume"]) for x in bars[a : b + 1])


def _alternate_legs(lows: list[dict], highs: list[dict], *, first: str) -> list[tuple[dict, dict]]:
    tagged = [(p["index"], "L", p) for p in lows] + [(p["index"], "H", p) for p in highs]
    tagged.sort(key=lambda x: (x[0], 0 if x[1] == first else 1))
    second = "H" if first == "L" else "L"
    legs: list[tuple[dict, dict]] = []
    pending = None
    for _, kind, point in tagged:
        if kind == first:
            pending = point
        elif pending is not None and kind == second:
            if point["index"] <= pending["index"]:
                continue
            legs.append((pending, point))
            pending = None
    return legs


def _event(family: str, side: str, confirm_ms: int, invalidation: float | None, detail: dict[str, Any]) -> dict[str, Any]:
    return {
        "family": family,
        "side": side,
        "confirm_ms": int(confirm_ms),
        "invalidation_level": invalidation,
        "detail": detail,
    }


def detect_decay(bars: list[dict], idx: int, side: str) -> dict[str, Any] | None:
    visible = bars[: idx + 1]
    now = int(visible[idx]["available_at_ms"])
    lows = confirmed_swings(visible, "low")
    highs = confirmed_swings(visible, "high")
    if side == "DOWN":
        legs = _alternate_legs(lows, highs, first="L")
        if len(legs) < DECAY_LEGS:
            return None
        last = legs[-DECAY_LEGS:]
        if int(last[-1][1]["confirm_ms"]) != now:
            return None
        heights = [h["price"] - lo["price"] for lo, h in last]
        durs = [h["index"] - lo["index"] for lo, h in last]
        vols = [_vol_sum(visible, lo["index"], h["index"]) for lo, h in last]
        if not (heights[0] > heights[1] > heights[2] > 0):
            return None
        if not (durs[0] >= durs[1] >= durs[2] > 0):
            return None
        if not (vols[0] >= vols[1] >= vols[2] > 0):
            return None
        inv = float(last[-1][1]["price"])
        return _event("DECAY", "DOWN", now, inv, {"heights": heights, "durations": durs})
    legs = _alternate_legs(lows, highs, first="H")
    if len(legs) < DECAY_LEGS:
        return None
    last = legs[-DECAY_LEGS:]
    if int(last[-1][1]["confirm_ms"]) != now:
        return None
    depths = [hi["price"] - lo["price"] for hi, lo in last]
    durs = [lo["index"] - hi["index"] for hi, lo in last]
    vols = [_vol_sum(visible, hi["index"], lo["index"]) for hi, lo in last]
    if not (depths[0] > depths[1] > depths[2] > 0):
        return None
    if not (durs[0] >= durs[1] >= durs[2] > 0):
        return None
    if not (vols[0] >= vols[1] >= vols[2] > 0):
        return None
    inv = float(last[-1][1]["price"])
    return _event("DECAY", "UP", now, inv, {"depths": depths, "durations": durs})


def detect_retest(bars: list[dict], idx: int, side: str) -> dict[str, Any] | None:
    visible = bars[: idx + 1]
    now = int(visible[idx]["available_at_ms"])
    scale = atr(visible)
    if scale <= 0:
        return None
    cluster = RETEST_CLUSTER_ATR * scale
    buf = BREAK_BUFFER_ATR * scale
    lows = confirmed_swings(visible, "low")
    highs = confirmed_swings(visible, "high")
    if side == "DOWN":
        recent = lows[-8:]
        if len(recent) < RETEST_MIN_TESTS:
            return None
        level = min(p["price"] for p in recent)
        tests = [p for p in recent if abs(p["price"] - level) <= cluster]
        if len(tests) < RETEST_MIN_TESTS:
            return None
        amps: list[float] = []
        last_high = None
        for test in tests:
            later = [h for h in highs if h["index"] > test["index"]]
            if not later:
                break
            last_high = later[0]
            amps.append(last_high["price"] - test["price"])
        if len(amps) < RETEST_MIN_TESTS:
            return None
        if last_high is None or int(last_high["confirm_ms"]) != now:
            return None
        if not all(amps[i] > amps[i + 1] > 0 for i in range(len(amps) - 1)):
            return None
        if float(visible[idx]["close"]) < level - buf:
            return None
        return _event("RETEST", "DOWN", now, float(last_high["price"]), {"level": level, "n_tests": len(tests), "amps": amps})
    recent = highs[-8:]
    if len(recent) < RETEST_MIN_TESTS:
        return None
    level = max(p["price"] for p in recent)
    tests = [p for p in recent if abs(p["price"] - level) <= cluster]
    if len(tests) < RETEST_MIN_TESTS:
        return None
    amps = []
    last_low = None
    for test in tests:
        later = [lo for lo in lows if lo["index"] > test["index"]]
        if not later:
            break
        last_low = later[0]
        amps.append(test["price"] - last_low["price"])
    if len(amps) < RETEST_MIN_TESTS:
        return None
    if last_low is None or int(last_low["confirm_ms"]) != now:
        return None
    if not all(amps[i] > amps[i + 1] > 0 for i in range(len(amps) - 1)):
        return None
    if float(visible[idx]["close"]) > level + buf:
        return None
    return _event("RETEST", "UP", now, float(last_low["price"]), {"level": level, "n_tests": len(tests), "amps": amps})


def detect_failed_reclaim(bars: list[dict], idx: int, side: str) -> dict[str, Any] | None:
    visible = bars[: idx + 1]
    break_idx = idx - 2
    if break_idx < FAILED_RECLAIM_LOCAL:
        return None
    after = visible[break_idx + 1 : idx + 1]
    if len(after) != 2:
        return None
    scale = atr(visible)
    buf = BREAK_BUFFER_ATR * max(scale, 1e-12)
    vwap = rolling_vwap(visible)
    if vwap is None:
        return None
    now = int(visible[idx]["available_at_ms"])
    if side == "DOWN":
        support = min(float(b["low"]) for b in visible[break_idx - FAILED_RECLAIM_LOCAL : break_idx])
        if float(visible[break_idx]["close"]) >= support - buf:
            return None
        if any(float(b["close"]) > support for b in after):
            return None
        if float(visible[idx]["close"]) >= vwap:
            return None
        return _event(
            "FAILED_RECLAIM",
            "DOWN",
            now,
            support,
            {"break_idx": break_idx, "support": support, "vwap": vwap, "seal_bars": len(after)},
        )
    resistance = max(float(b["high"]) for b in visible[break_idx - FAILED_RECLAIM_LOCAL : break_idx])
    if float(visible[break_idx]["close"]) <= resistance + buf:
        return None
    if any(float(b["close"]) < resistance for b in after):
        return None
    if float(visible[idx]["close"]) <= vwap:
        return None
    return _event(
        "FAILED_RECLAIM",
        "UP",
        now,
        resistance,
        {"break_idx": break_idx, "resistance": resistance, "vwap": vwap, "seal_bars": len(after)},
    )


def detect_compression(bars: list[dict], idx: int, side: str) -> dict[str, Any] | None:
    if idx + 1 < COMPRESSION_SLOW:
        return None
    if idx > 0 and detect_compression_raw(bars, idx - 1, side) is not None:
        return None
    return detect_compression_raw(bars, idx, side)


def detect_compression_raw(bars: list[dict], idx: int, side: str) -> dict[str, Any] | None:
    visible = bars[: idx + 1]
    if len(visible) < COMPRESSION_SLOW:
        return None
    fast = visible[-COMPRESSION_FAST:]
    slow = visible[-COMPRESSION_SLOW:]
    fast_range = max(float(b["high"]) for b in fast) - min(float(b["low"]) for b in fast)
    slow_range = max(float(b["high"]) for b in slow) - min(float(b["low"]) for b in slow)
    if slow_range <= 0 or fast_range / slow_range >= COMPRESSION_RATIO:
        return None
    scale = atr(visible)
    pin = PIN_ATR * max(scale, 1e-12)
    buf = BREAK_BUFFER_ATR * max(scale, 1e-12)
    close = float(visible[idx]["close"])
    slow_hi = max(float(b["high"]) for b in slow)
    slow_lo = min(float(b["low"]) for b in slow)
    loc = (close - slow_lo) / slow_range
    now = int(visible[idx]["available_at_ms"])
    if side == "DOWN":
        support = slow_lo
        if loc > 0.25:
            return None
        if abs(float(visible[idx]["low"]) - support) > pin:
            return None
        if close < support - buf:
            return None
        inv = max(float(b["high"]) for b in fast)
        return _event("COMPRESSION", "DOWN", now, inv, {"ratio": fast_range / slow_range, "location": loc, "support": support})
    resistance = slow_hi
    if loc < 0.75:
        return None
    if abs(float(visible[idx]["high"]) - resistance) > pin:
        return None
    if close > resistance + buf:
        return None
    inv = min(float(b["low"]) for b in fast)
    return _event("COMPRESSION", "UP", now, inv, {"ratio": fast_range / slow_range, "location": loc, "resistance": resistance})


def scan_structural_events(bars: list[dict]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for idx in range(len(bars)):
        for side in ("DOWN", "UP"):
            for detector in (detect_decay, detect_retest, detect_failed_reclaim, detect_compression):
                ev = detector(bars, idx, side)
                if ev is not None:
                    events.append(ev)
    return events


def median_or_none(values: list[float]) -> float | None:
    if not values:
        return None
    return float(median(values))
