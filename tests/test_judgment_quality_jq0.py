"""JQ0 forward path labels: not close-to-close, no live leak."""
from __future__ import annotations

from engine.orthogonal.judgment_quality import (
    BAR_3M_MS,
    FORWARD_DOWN,
    FORWARD_MIXED,
    FORWARD_RANGE,
    FORWARD_UP,
    HORIZON_2H,
    HORIZON_30M,
    INTRABAR_NOT_VALIDATED,
    label_forward_horizons,
    label_forward_window,
)

ENTRY = 100.0
T0 = 8_000 * 60 * 1000  # aligned-ish


def _bar(close_ms: int, close: float, *, low: float | None = None, high: float | None = None) -> dict:
    open_ms = close_ms - BAR_3M_MS
    c = float(close)
    return {
        "open_time_ms": open_ms,
        "close_time_ms": close_ms,
        "open": c,
        "high": float(high if high is not None else c),
        "low": float(low if low is not None else c),
        "close": c,
        "volume": 1.0,
    }


def _series(as_of: int, closes: list[tuple[float, float, float]]) -> list[dict]:
    """closes: (low, close, high) after as_of, 3m each. Includes an entry bar at as_of."""
    rows = [_bar(as_of, ENTRY, low=ENTRY, high=ENTRY)]
    t = as_of
    for low, close, high in closes:
        t += BAR_3M_MS
        rows.append(_bar(t, close, low=low, high=high))
    return rows


def test_down_then_bounce_close_near_origin_is_forward_down_not_range():
    as_of = T0
    # 1.2% down, then recover to origin. Close-to-close looks like chop.
    path = [(98.8, 98.85, 99.0)]
    remaining = max(1, int((2 * 60 * 60 * 1000) / BAR_3M_MS) - 1)
    for i in range(remaining):
        frac = (i + 1) / remaining
        close = 98.85 + (ENTRY - 98.85) * frac
        path.append((min(98.8, close), close, max(close, 99.0)))
    path[-1] = (98.8, 99.97, 99.99)
    rows = _series(as_of, path)
    lab = label_forward_window(rows, as_of_ms=as_of, horizon=HORIZON_2H)
    assert lab.label == FORWARD_DOWN
    assert lab.first_side == "DOWN"
    assert lab.max_down_pct >= 0.011
    assert abs(lab.end_return_pct) < 0.005
    assert lab.close_would_have_been == FORWARD_RANGE
    assert lab.timing_validity == INTRABAR_NOT_VALIDATED
    assert lab.grants_entry_permission is False


def test_tiny_both_sides_is_range():
    as_of = T0
    path = [(99.9, 100.05, 100.15), (99.92, 99.98, 100.1)] * 20
    lab = label_forward_window(_series(as_of, path), as_of_ms=as_of, horizon=HORIZON_30M)
    assert lab.label == FORWARD_RANGE
    assert lab.max_up_pct < 0.004
    assert lab.max_down_pct < 0.004


def test_both_sides_large_is_mixed():
    as_of = T0
    path = [(98.5, 99.0, 99.2)] + [(99.0, 100.9, 101.2)] * 10
    lab = label_forward_window(_series(as_of, path), as_of_ms=as_of, horizon=HORIZON_2H)
    assert lab.label == FORWARD_MIXED
    assert lab.max_down_pct >= 0.008
    assert lab.max_up_pct >= 0.008


def test_future_only_no_lookahead_from_past_spike():
    as_of = T0
    past_spike = _bar(as_of - BAR_3M_MS, 90.0, low=90.0, high=90.0)
    future = _series(as_of, [(100.2, 100.3, 100.4)] * 12)
    rows = [past_spike] + future
    lab = label_forward_window(rows, as_of_ms=as_of, horizon=HORIZON_30M)
    assert lab.max_down_pct < 0.05
    assert lab.label in {FORWARD_RANGE, FORWARD_UP, FORWARD_MIXED}


def test_three_horizons_and_intrabar_flag():
    as_of = T0
    path = [(99.2, 100.6, 100.8)] * 200
    rows = _series(as_of, path)
    all_h = label_forward_horizons(rows, as_of_ms=as_of)
    assert set(all_h) == {"30m", "2h", "8h"}
    assert all(v.timing_validity == INTRABAR_NOT_VALIDATED for v in all_h.values())
    assert all_h["30m"].horizon_ms == 30 * 60 * 1000
    assert all(v.grants_entry_permission is False for v in all_h.values())
    # 30m of +0.6% is UP; must not use 8h close to relabel 30m
    assert all_h[HORIZON_30M].label in {FORWARD_UP, FORWARD_RANGE, FORWARD_MIXED}
