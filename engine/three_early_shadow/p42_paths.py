"""P4.2 minimum causal structure paths. Shadow only; grants no live permission.

Paths, not independent family votes. As-of 15m, no repaint.
"""
from __future__ import annotations

from typing import Any

from engine.three_early_shadow.p4_events import (
    BREAK_BUFFER_ATR,
    COMPRESSION_FAST,
    COMPRESSION_RATIO,
    COMPRESSION_SLOW,
    PIN_ATR,
    RETEST_CLUSTER_ATR,
    RETEST_MIN_TESTS,
    atr,
    confirmed_swings,
)

SEAL_BARS = 2
DECAY_LEGS = 3

PATH_LH_FAILED_RECLAIM = "LOWER_HIGH_FAILED_RECLAIM"
PATH_SUPPORT_DECAY = "SUPPORT_TEST_REBOUND_DECAY"
PATH_BELOW_COMPRESSION = "BELOW_SUPPORT_COMPRESSION"
PATH_HL_FAILED_BREAKDOWN = "HIGHER_LOW_FAILED_BREAKDOWN"
PATH_RESIST_DECAY = "RESISTANCE_TEST_PULLBACK_DECAY"
PATH_ABOVE_COMPRESSION = "ABOVE_RESISTANCE_COMPRESSION"

SETUP_BY_PATH = {
    PATH_LH_FAILED_RECLAIM: "FAILED_RECLAIM_ENTRY",
    PATH_SUPPORT_DECAY: "FIRST_PULLBACK_FAIL_ENTRY",
    PATH_BELOW_COMPRESSION: "PREBREAK_COMPRESSION_ENTRY",
    PATH_HL_FAILED_BREAKDOWN: "FAILED_RECLAIM_ENTRY",
    PATH_RESIST_DECAY: "FIRST_PULLBACK_FAIL_ENTRY",
    PATH_ABOVE_COMPRESSION: "PREBREAK_COMPRESSION_ENTRY",
}

DOWN_PATHS = (PATH_LH_FAILED_RECLAIM, PATH_SUPPORT_DECAY, PATH_BELOW_COMPRESSION)
UP_PATHS = (PATH_HL_FAILED_BREAKDOWN, PATH_RESIST_DECAY, PATH_ABOVE_COMPRESSION)


def _event(
    path: str,
    side: str,
    confirm_ms: int,
    *,
    registered_level: float,
    invalidation_price: float,
    entry_px: float,
    detail: dict[str, Any],
) -> dict[str, Any]:
    dist = abs(float(entry_px) - float(invalidation_price))
    return {
        "path": path,
        "side": side,
        "confirm_ms": int(confirm_ms),
        "setup_type": SETUP_BY_PATH[path],
        "entry_time": int(confirm_ms),
        "registered_level": float(registered_level),
        "invalidation_price": float(invalidation_price),
        "distance_to_invalidation": round(dist, 8),
        "local_extension": None,
        "macro_stretch": None,
        "entry_freshness": None,
        "extension_status": "NOT_EVALUATED",
        "grants_entry_permission": False,
        "grants_trend_open": False,
        "grants_leverage": False,
        "detail": detail,
    }


def _vol_sum(bars: list[dict], a: int, b: int) -> float:
    return sum(float(x["volume"]) for x in bars[a : b + 1])


def _pair_highs(highs: list[dict]) -> list[tuple[dict, dict]]:
    out: list[tuple[dict, dict]] = []
    for i in range(1, len(highs)):
        h1, h2 = highs[i - 1], highs[i]
        if h2["index"] <= h1["index"]:
            continue
        if float(h2["price"]) < float(h1["price"]):
            out.append((h1, h2))
    return out


def _pair_lows(lows: list[dict]) -> list[tuple[dict, dict]]:
    out: list[tuple[dict, dict]] = []
    for i in range(1, len(lows)):
        l1, l2 = lows[i - 1], lows[i]
        if l2["index"] <= l1["index"]:
            continue
        if float(l2["price"]) > float(l1["price"]):
            out.append((l1, l2))
    return out


def _swing_between(points: list[dict], left: int, right: int, *, pick: str) -> dict | None:
    inner = [p for p in points if left < int(p["index"]) < right]
    if not inner:
        return None
    if pick == "min":
        return min(inner, key=lambda p: (float(p["price"]), int(p["index"])))
    return max(inner, key=lambda p: (float(p["price"]), int(p["index"])))


def detect_lower_high_failed_reclaim(bars: list[dict], idx: int) -> dict[str, Any] | None:
    break_idx = idx - SEAL_BARS
    if break_idx < 4:
        return None
    visible = bars[: idx + 1]
    after = visible[break_idx + 1 : idx + 1]
    if len(after) != SEAL_BARS:
        return None
    highs = confirmed_swings(visible[: break_idx + 1], "high")
    lows = confirmed_swings(visible[: break_idx + 1], "low")
    scale = atr(visible)
    buf = BREAK_BUFFER_ATR * max(scale, 1e-12)
    now = int(visible[idx]["available_at_ms"])
    brk_close = float(visible[break_idx]["close"])
    for h1, h2 in reversed(_pair_highs(highs)):
        support = _swing_between(lows, int(h1["index"]), int(h2["index"]), pick="min")
        if support is None:
            continue
        level = float(support["price"])
        if brk_close >= level - buf:
            continue
        if any(float(b["close"]) > level for b in after):
            continue
        if int(h2["confirm_ms"]) > int(visible[break_idx]["available_at_ms"]):
            continue
        return _event(
            PATH_LH_FAILED_RECLAIM,
            "DOWN",
            now,
            registered_level=level,
            invalidation_price=float(h2["price"]),
            entry_px=float(visible[idx]["close"]),
            detail={
                "h1": h1["price"],
                "h2": h2["price"],
                "support_index": support["index"],
                "break_idx": break_idx,
            },
        )
    return None


def detect_higher_low_failed_breakdown(bars: list[dict], idx: int) -> dict[str, Any] | None:
    probe_idx = idx - SEAL_BARS
    if probe_idx < 4:
        return None
    visible = bars[: idx + 1]
    after = visible[probe_idx + 1 : idx + 1]
    if len(after) != SEAL_BARS:
        return None
    lows = confirmed_swings(visible[: probe_idx + 1], "low")
    scale = atr(visible)
    buf = BREAK_BUFFER_ATR * max(scale, 1e-12)
    now = int(visible[idx]["available_at_ms"])
    probe = visible[probe_idx]
    for _l1, l2 in reversed(_pair_lows(lows)):
        level = float(l2["price"])
        if float(probe["low"]) >= level - buf:
            continue
        if float(probe["close"]) >= level:
            continue
        if any(float(b["close"]) < level for b in after):
            continue
        if int(l2["confirm_ms"]) > int(probe["available_at_ms"]):
            continue
        return _event(
            PATH_HL_FAILED_BREAKDOWN,
            "UP",
            now,
            registered_level=level,
            invalidation_price=level,
            entry_px=float(visible[idx]["close"]),
            detail={"l2": l2["price"], "l1": _l1["price"], "probe_idx": probe_idx},
        )
    return None


def _tests_of_frozen_level(
    swings: list[dict],
    *,
    level_px: float,
    cluster: float,
    later_only: bool,
    origin_idx: int,
    side: str,
) -> tuple[list[dict], bool]:
    tests = []
    superseded = False
    for p in swings:
        if later_only and int(p["index"]) < origin_idx:
            continue
        px = float(p["price"])
        if side == "DOWN" and px < level_px - cluster:
            superseded = True
            break
        if side == "UP" and px > level_px + cluster:
            superseded = True
            break
        if abs(px - level_px) <= cluster:
            tests.append(p)
    return tests, superseded


def detect_support_test_rebound_decay(bars: list[dict], idx: int) -> dict[str, Any] | None:
    visible = bars[: idx + 1]
    now = int(visible[idx]["available_at_ms"])
    scale = atr(visible)
    if scale <= 0:
        return None
    cluster = RETEST_CLUSTER_ATR * scale
    buf = BREAK_BUFFER_ATR * max(scale, 1e-12)
    lows = confirmed_swings(visible, "low")
    highs = confirmed_swings(visible, "high")
    close = float(visible[idx]["close"])
    for origin in lows:
        level = float(origin["price"])
        tests, superseded = _tests_of_frozen_level(
            lows, level_px=level, cluster=cluster, later_only=False, origin_idx=int(origin["index"]), side="DOWN",
        )
        if superseded or len(tests) < RETEST_MIN_TESTS:
            continue
        tests = tests[:RETEST_MIN_TESTS] if len(tests) >= RETEST_MIN_TESTS else tests
        if len(tests) < RETEST_MIN_TESTS:
            continue
        amps: list[float] = []
        durs: list[int] = []
        vols: list[float] = []
        last_high = None
        ok = True
        for test in tests[:RETEST_MIN_TESTS]:
            later = [h for h in highs if h["index"] > test["index"]]
            if not later:
                ok = False
                break
            last_high = later[0]
            amps.append(last_high["price"] - test["price"])
            durs.append(int(last_high["index"]) - int(test["index"]))
            vols.append(_vol_sum(visible, int(test["index"]), int(last_high["index"])))
        if not ok or last_high is None:
            continue
        if int(last_high["confirm_ms"]) != now:
            continue
        if close < level - buf:
            continue
        if not (amps[0] > amps[1] > amps[2] > 0):
            continue
        if not (durs[0] >= durs[1] >= durs[2] > 0):
            continue
        if not (vols[0] >= vols[1] >= vols[2] > 0):
            continue
        return _event(
            PATH_SUPPORT_DECAY,
            "DOWN",
            now,
            registered_level=level,
            invalidation_price=float(last_high["price"]),
            entry_px=close,
            detail={"n_tests": len(tests), "amps": amps, "superseded": superseded},
        )
    return None


def detect_resistance_test_pullback_decay(bars: list[dict], idx: int) -> dict[str, Any] | None:
    visible = bars[: idx + 1]
    now = int(visible[idx]["available_at_ms"])
    scale = atr(visible)
    if scale <= 0:
        return None
    cluster = RETEST_CLUSTER_ATR * scale
    buf = BREAK_BUFFER_ATR * max(scale, 1e-12)
    lows = confirmed_swings(visible, "low")
    highs = confirmed_swings(visible, "high")
    close = float(visible[idx]["close"])
    for origin in highs:
        level = float(origin["price"])
        tests, superseded = _tests_of_frozen_level(
            highs, level_px=level, cluster=cluster, later_only=False, origin_idx=int(origin["index"]), side="UP",
        )
        if superseded or len(tests) < RETEST_MIN_TESTS:
            continue
        amps: list[float] = []
        durs: list[int] = []
        vols: list[float] = []
        last_low = None
        ok = True
        for test in tests[:RETEST_MIN_TESTS]:
            later = [lo for lo in lows if lo["index"] > test["index"]]
            if not later:
                ok = False
                break
            last_low = later[0]
            amps.append(test["price"] - last_low["price"])
            durs.append(int(last_low["index"]) - int(test["index"]))
            vols.append(_vol_sum(visible, int(test["index"]), int(last_low["index"])))
        if not ok or last_low is None:
            continue
        if int(last_low["confirm_ms"]) != now:
            continue
        if close > level + buf:
            continue
        if not (amps[0] > amps[1] > amps[2] > 0):
            continue
        if not (durs[0] >= durs[1] >= durs[2] > 0):
            continue
        if not (vols[0] >= vols[1] >= vols[2] > 0):
            continue
        return _event(
            PATH_RESIST_DECAY,
            "UP",
            now,
            registered_level=level,
            invalidation_price=float(last_low["price"]),
            entry_px=close,
            detail={"n_tests": len(tests), "amps": amps, "superseded": superseded},
        )
    return None


def detect_below_support_compression(bars: list[dict], idx: int) -> dict[str, Any] | None:
    if idx + 1 < COMPRESSION_SLOW:
        return None
    visible = bars[: idx + 1]
    if idx > 0 and detect_below_support_compression(bars, idx - 1) is not None:
        return None
    lows = confirmed_swings(visible, "low")
    if not lows:
        return None
    support = lows[-1]
    level = float(support["price"])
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
    slow_lo = min(float(b["low"]) for b in slow)
    loc = (close - slow_lo) / slow_range
    if loc > 0.25:
        return None
    if abs(float(visible[idx]["low"]) - level) > pin and abs(float(visible[idx]["low"]) - slow_lo) > pin:
        return None
    if close < level - buf:
        return None
    now = int(visible[idx]["available_at_ms"])
    inv = max(float(b["high"]) for b in fast)
    return _event(
        PATH_BELOW_COMPRESSION,
        "DOWN",
        now,
        registered_level=level,
        invalidation_price=inv,
        entry_px=close,
        detail={"ratio": fast_range / slow_range, "location": loc, "support": level},
    )


def detect_above_resistance_compression(bars: list[dict], idx: int) -> dict[str, Any] | None:
    if idx + 1 < COMPRESSION_SLOW:
        return None
    visible = bars[: idx + 1]
    if idx > 0 and detect_above_resistance_compression(bars, idx - 1) is not None:
        return None
    highs = confirmed_swings(visible, "high")
    if not highs:
        return None
    resistance = highs[-1]
    level = float(resistance["price"])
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
    slow_lo = min(float(b["low"]) for b in slow)
    loc = (close - slow_lo) / slow_range
    if loc < 0.75:
        return None
    if abs(float(visible[idx]["high"]) - level) > pin:
        return None
    if close > level + buf:
        return None
    now = int(visible[idx]["available_at_ms"])
    inv = min(float(b["low"]) for b in fast)
    return _event(
        PATH_ABOVE_COMPRESSION,
        "UP",
        now,
        registered_level=level,
        invalidation_price=inv,
        entry_px=close,
        detail={"ratio": fast_range / slow_range, "location": loc, "resistance": level},
    )


DETECTORS = (
    detect_lower_high_failed_reclaim,
    detect_support_test_rebound_decay,
    detect_below_support_compression,
    detect_higher_low_failed_breakdown,
    detect_resistance_test_pullback_decay,
    detect_above_resistance_compression,
)


def scan_min_paths(bars: list[dict]) -> list[dict[str, Any]]:
    """Causal paths with unique (path, side, registered_level, confirm_ms). No live grant."""
    seen: set[tuple] = set()
    out: list[dict[str, Any]] = []
    for idx in range(len(bars)):
        for det in DETECTORS:
            ev = det(bars, idx)
            if ev is None:
                continue
            key = (
                ev["path"],
                ev["side"],
                round(float(ev["registered_level"]), 2),
                int(ev["confirm_ms"]),
            )
            if key in seen:
                continue
            seen.add(key)
            out.append(ev)
    return out
