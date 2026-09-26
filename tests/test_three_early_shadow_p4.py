"""P4 clocks, as-of events, chase cannot count as early entry."""
from __future__ import annotations

from engine.three_early_shadow.p4_acceptance import decide, pack_side
from engine.three_early_shadow.p4_clocks import assemble_clocks
from engine.three_early_shadow.p4_events import (
    confirmed_swings,
    detect_decay,
    detect_failed_reclaim,
    scan_structural_events,
)
from engine.three_early_shadow.p38a_timing import confirmation_lead_minutes


BAR_MS = 15 * 60 * 1000


def _bar(i: int, low: float, high: float, close: float, volume: float = 10.0) -> dict:
    start = 1_000_000 + i * BAR_MS
    return {
        "start_ms": start,
        "end_ms": start + BAR_MS,
        "available_at_ms": start + BAR_MS + 1000,
        "open": close,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }


def _flat(n: int, px: float = 100.0, vol: float = 10.0) -> list[dict]:
    return [_bar(i, px - 0.4, px + 0.4, px, vol) for i in range(n)]


def test_p38a_positive_is_early():
    assert confirmation_lead_minutes(1_000_000, 1_000_000 - 30 * 60 * 1000) == 30.0


def test_swing_not_confirmed_until_right_bars_exist():
    bars = _flat(10, 100.0)
    bars[4] = _bar(4, 90.0, 100.4, 91.0)
    assert confirmed_swings(bars[:5], "low") == []
    assert confirmed_swings(bars[:7], "low")
    assert confirmed_swings(bars[:7], "low")[0]["confirm_ms"] == bars[6]["available_at_ms"]


def test_decay_down_needs_three_shrinking_bounces():
    segs = [
        (10, 90.0, 30.0, "L"),
        (16, 98.0, 30.0, "H"),
        (22, 91.0, 20.0, "L"),
        (28, 96.0, 20.0, "H"),
        (34, 92.0, 10.0, "L"),
        (40, 94.5, 10.0, "H"),
        (49, 94.0, 10.0, "H"),
    ]
    series = [(0, 100.0, 30.0, "H")] + segs
    path_i = [p[0] for p in series]
    path_px = [p[1] for p in series]
    path_vol = [p[2] for p in series]
    bars = []
    for i in range(50):
        k = 0
        while k + 1 < len(path_i) and path_i[k + 1] < i:
            k += 1
        t = (i - path_i[k]) / (path_i[k + 1] - path_i[k])
        px = path_px[k] + (path_px[k + 1] - path_px[k]) * t
        vol = path_vol[k] + (path_vol[k + 1] - path_vol[k]) * t
        bars.append(_bar(i, px - 0.2, px + 0.2, px, vol))
    for i, px, vol, kind in segs[:-1]:
        if kind == "L":
            for j in (i - 2, i - 1, i + 1, i + 2):
                mid = px + 2.0
                bars[j] = _bar(j, mid - 0.1, mid + 0.1, mid, vol)
            bars[i] = _bar(i, px, px + 0.4, px + 0.2, vol)
        else:
            for j in (i - 2, i - 1, i + 1, i + 2):
                mid = px - 2.0
                bars[j] = _bar(j, mid - 0.1, mid + 0.1, mid, vol)
            bars[i] = _bar(i, px - 0.4, px, px - 0.2, vol)
    assert detect_decay(bars, 39, "DOWN") is None
    ev = detect_decay(bars, 42, "DOWN")
    assert ev is not None
    assert ev["family"] == "DECAY"
    assert ev["side"] == "DOWN"
    assert ev["invalidation_level"] == 94.5


def test_failed_reclaim_down_is_local_not_p36_breakout():
    bars = _flat(30, 100.0)
    for i in range(20, 28):
        bars[i] = _bar(i, 99.6, 100.4, 100.0)
    bars[28] = _bar(28, 97.0, 99.0, 97.5)
    bars[29] = _bar(29, 97.0, 99.2, 98.0)
    bars.append(_bar(30, 97.0, 99.0, 97.8))
    ev = detect_failed_reclaim(bars, 30, "DOWN")
    assert ev is not None
    assert ev["family"] == "FAILED_RECLAIM"
    assert ev["detail"]["support"] >= 99.0


def test_future_bars_cannot_create_events():
    bars = _flat(45, 100.0, vol=30.0)
    bars[10] = _bar(10, 90.0, 91.0, 90.5, 30.0)
    bars[16] = _bar(16, 97.0, 98.0, 97.5, 30.0)
    bars[22] = _bar(22, 91.0, 92.0, 91.4, 20.0)
    bars[28] = _bar(28, 95.0, 96.0, 95.5, 20.0)
    bars[34] = _bar(34, 92.0, 93.0, 92.3, 10.0)
    bars[40] = _bar(40, 93.5, 94.5, 94.2, 10.0)
    early = scan_structural_events(bars[:41])
    assert all(e["confirm_ms"] <= bars[40]["available_at_ms"] for e in early)


def test_clocks_and_chase_not_early():
    breakout = 2_000_000
    events = [
        {"family": "DECAY", "side": "DOWN", "confirm_ms": breakout - 60 * 60 * 1000, "invalidation_level": 100.0},
        {"family": "COMPRESSION", "side": "DOWN", "confirm_ms": breakout - 30 * 60 * 1000, "invalidation_level": 101.0},
    ]
    early = assemble_clocks(events, side="DOWN", breakout_ms=breakout)
    assert early["watch_status"] == "EARLY_BEFORE_BREAKOUT"
    assert early["determination_status"] == "EARLY_BEFORE_BREAKOUT"
    assert early["entry_status"] == "EARLY_BEFORE_BREAKOUT"
    assert early["invalidation_level"] == 101.0
    late_events = [
        {"family": "DECAY", "side": "DOWN", "confirm_ms": breakout + 60 * 60 * 1000, "invalidation_level": 100.0},
        {"family": "RETEST", "side": "DOWN", "confirm_ms": breakout + 90 * 60 * 1000, "invalidation_level": 101.0},
    ]
    late = assemble_clocks(late_events, side="DOWN", breakout_ms=breakout)
    assert late["entry_status"] == "CHASE_NOT_EARLY"
    assert late["ENTRY_TIME"] is None
    assert late["entry_is_chase"] is True


def test_miss_labeled_and_chase_cannot_pass_acceptance():
    rows = [
        {
            "side": "UP",
            "WATCH_TIME": None,
            "DETERMINATION_TIME": None,
            "watch_lead_minutes": None,
            "determination_lead_minutes": None,
            "watch_status": "MISS_NO_WATCH",
            "determination_status": "MISS_NO_DETERMINATION",
            "entry_status": "MISS_NO_ENTRY",
            "invalidation_level": None,
        },
        {
            "side": "UP",
            "WATCH_TIME": 1,
            "DETERMINATION_TIME": 1,
            "watch_lead_minutes": 40.0,
            "determination_lead_minutes": 20.0,
            "watch_status": "EARLY_BEFORE_BREAKOUT",
            "determination_status": "EARLY_BEFORE_BREAKOUT",
            "entry_status": "EARLY_BEFORE_BREAKOUT",
            "invalidation_level": 12.0,
        },
        {
            "side": "DOWN",
            "WATCH_TIME": 1,
            "DETERMINATION_TIME": 1,
            "watch_lead_minutes": 15.0,
            "determination_lead_minutes": 10.0,
            "watch_status": "EARLY_BEFORE_BREAKOUT",
            "determination_status": "EARLY_BEFORE_BREAKOUT",
            "entry_status": "CHASE_NOT_EARLY",
            "invalidation_level": 9.0,
        },
        {
            "side": "DOWN",
            "WATCH_TIME": 1,
            "DETERMINATION_TIME": 1,
            "watch_lead_minutes": 25.0,
            "determination_lead_minutes": 12.0,
            "watch_status": "EARLY_BEFORE_BREAKOUT",
            "determination_status": "EARLY_BEFORE_BREAKOUT",
            "entry_status": "EARLY_BEFORE_BREAKOUT",
            "invalidation_level": 8.0,
        },
    ]
    up = pack_side(rows, "UP")
    down = pack_side(rows, "DOWN")
    assert up["n_miss_watch"] == 1
    assert up["misses_not_silently_dropped"] is True
    assert down["n_chase_not_early"] == 1
    assert down["n_chase_labeled_as_early"] == 0
    out = decide({"UP": up, "DOWN": down}, {"UP": up, "DOWN": down})
    assert out["entry_has_invalidation_and_chase_not_early"] is True
    assert out["arm_extension_leverage_pnl"] == "NOT_IN_SCOPE"
