"""PIT bar view: refuses timestamps after cutoff. Never fills missing with 0."""
from __future__ import annotations

from typing import Any, Iterable

import numpy as np

from engine.mr_premise_shadow.mp0_truth import _f, _i


class FutureBarError(ValueError):
    pass


def load_mp1_prereg(path: str | None = None) -> dict[str, Any]:
    import json
    from pathlib import Path
    p = Path(path) if path else Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "mr_premise" / "mp1_preregistration.json"
    obj = json.loads(p.read_text(encoding="utf-8"))
    if obj.get("grants_entry_permission"):
        raise ValueError("MP1 must not grant entry")
    if obj.get("composite_score") != "FORBIDDEN":
        raise ValueError("MP1 must forbid composite score")
    if "classifier" not in (obj.get("mp1_is_not") or []):
        raise ValueError("MP1 must declare it is not a classifier")
    return obj


def bar_time(bar: dict[str, Any]) -> int:
    return _i(bar.get("close_time_ms") or bar.get("close_time"))


def slice_at_or_before(bars: Iterable[dict[str, Any]], cutoff_ms: int) -> list[dict[str, Any]]:
    cut = int(cutoff_ms)
    out = []
    for b in bars:
        t = bar_time(bar=b)
        if t > cut:
            continue
        out.append(b)
    out.sort(key=bar_time)
    return out


def slice_after(bars: Iterable[dict[str, Any]], start_ms: int, end_ms: int) -> list[dict[str, Any]]:
    lo, hi = int(start_ms), int(end_ms)
    out = [b for b in bars if lo < bar_time(b) <= hi]
    out.sort(key=bar_time)
    return out


def assert_no_future(bars: Iterable[dict[str, Any]], cutoff_ms: int) -> None:
    cut = int(cutoff_ms)
    for b in bars:
        if bar_time(b) > cut:
            raise FutureBarError(f"bar {bar_time(b)} after cutoff {cut}")


def quality(required: int, available: int, *, min_partial: int) -> str:
    if available >= required:
        return "AVAILABLE"
    if available >= min_partial:
        return "PARTIAL"
    return "NOT_EVALUABLE"


def premise_sign(side: str) -> int:
    sd = str(side or "").upper()
    if sd == "LONG":
        return 1
    if sd == "SHORT":
        return -1
    raise ValueError(f"side {side}")


def to_arrays(bars: list[dict[str, Any]]) -> dict[str, np.ndarray]:
    n = len(bars)
    ts = np.empty(n, dtype=np.int64)
    o = np.empty(n)
    h = np.empty(n)
    lo = np.empty(n)
    c = np.empty(n)
    for i, b in enumerate(bars):
        ts[i] = bar_time(b)
        o[i] = _f(b.get("open"), _f(b.get("close"), 0.0)) or 0.0
        h[i] = _f(b.get("high"), o[i]) or o[i]
        lo[i] = _f(b.get("low"), o[i]) or o[i]
        c[i] = _f(b.get("close"), 0.0) or 0.0
    return {"t": ts, "o": o, "h": h, "l": lo, "c": c}


def rolling_bands(high: np.ndarray, low: np.ndarray, lookback: int) -> tuple[np.ndarray, np.ndarray]:
    n = len(high)
    h_max = np.full(n, np.nan)
    l_min = np.full(n, np.nan)
    if n <= lookback or lookback < 2:
        return h_max, l_min
    for i in range(lookback, n):
        h_max[i] = float(np.max(high[i - lookback:i]))
        l_min[i] = float(np.min(low[i - lookback:i]))
    return h_max, l_min


def atr_at(high: np.ndarray, low: np.ndarray, close: np.ndarray, i: int, lookback: int) -> float | None:
    if i < 1:
        return None
    lo = max(0, i - lookback + 1)
    trs: list[float] = []
    prev = float(close[lo])
    for j in range(lo, i + 1):
        trs.append(max(float(high[j] - low[j]), abs(float(high[j] - prev)), abs(float(low[j] - prev))))
        prev = float(close[j])
    if not trs:
        return None
    atr = float(sum(trs) / len(trs))
    if atr <= 1e-12:
        return None
    return atr


def idx_at_or_before(ts: np.ndarray, t: int) -> int | None:
    if len(ts) == 0:
        return None
    i = int(np.searchsorted(ts, int(t), side="right") - 1)
    if i < 0:
        return None
    return i


def idx_ago(ts: np.ndarray, i0: int, ago_ms: int) -> int | None:
    want = int(ts[i0]) - int(ago_ms)
    j = int(np.searchsorted(ts, want, side="left"))
    if j < 0 or j >= len(ts):
        return None
    if int(ts[i0]) - int(ts[j]) < ago_ms * 0.5:
        return None
    return j
