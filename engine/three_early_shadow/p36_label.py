"""P3.6 label generator: structure → same-side breakout → future path.

Never labels a TREND without a same-side runtime breakout.
"""
from __future__ import annotations

from statistics import median
from typing import Any

LOOKBACK = 16
RECLAIM_BARS = 4  # 60 minutes of 15m
EVAL_BARS = 16  # 4h continuation window
BREAKOUT_ATR = 0.15
PULLBACK_ATR = 0.35
TREND_MFE_ATR = 1.0
SIPHON_AGAINST = 0.55
WARMUP_MS = 48 * 60 * 60 * 1000


def _atr(bars: list[dict], idx: int) -> float:
    window = bars[max(0, idx - 32): idx]
    if not window:
        return 1.0
    ranges = [max(b["high"] - b["low"], abs(b["close"] - b["open"])) for b in window]
    return max(median(ranges) * 0.6, 1e-9)


def structure_at(bars: list[dict], idx: int) -> dict[str, Any] | None:
    if idx < LOOKBACK + 1:
        return None
    history = bars[idx - LOOKBACK: idx]
    current = bars[idx]
    support = min(b["low"] for b in history)
    resistance = max(b["high"] for b in history)
    atr = _atr(bars, idx)
    down = current["close"] < support - BREAKOUT_ATR * atr
    up = current["close"] > resistance + BREAKOUT_ATR * atr
    side = "DOWN" if down else "UP" if up else "NONE"
    return {
        "support": support,
        "resistance": resistance,
        "atr": atr,
        "side": side,
        "level": support if down else resistance if up else None,
        "bar": current,
    }


def _invalidation(bars: list[dict], start: int, end: int, side: str, level: float) -> int | None:
    for bar in bars[start:end]:
        if side == "DOWN" and bar["close"] > level:
            return int(bar["available_at_ms"])
        if side == "UP" and bar["close"] < level:
            return int(bar["available_at_ms"])
    return None


def _mfe_atr(bars: list[dict], start: int, end: int, side: str, entry: float, atr: float) -> float:
    if side == "DOWN":
        fav = max((entry - b["low"]) / atr for b in bars[start:end]) if start < end else 0.0
    else:
        fav = max((b["high"] - entry) / atr for b in bars[start:end]) if start < end else 0.0
    return max(0.0, fav)


def _pullback_then_continue(bars: list[dict], idx: int, side: str, level: float, atr: float) -> bool:
    end = min(len(bars), idx + 1 + EVAL_BARS)
    entry = bars[idx]["close"]
    saw_pullback = False
    for bar in bars[idx + 1:end]:
        if side == "DOWN":
            if bar["close"] > level:
                return False
            if (bar["high"] - bars[idx]["close"]) / atr >= PULLBACK_ATR:
                saw_pullback = True
            if saw_pullback and bar["close"] < entry - 0.25 * atr:
                return True
        else:
            if bar["close"] < level:
                return False
            if (bars[idx]["close"] - bar["low"]) / atr >= PULLBACK_ATR:
                saw_pullback = True
            if saw_pullback and bar["close"] > entry + 0.25 * atr:
                return True
    return False


def label_breakout(
    bars: list[dict],
    idx: int,
    *,
    breadth_against: float | None,
) -> dict[str, Any] | None:
    struct = structure_at(bars, idx)
    if not struct or struct["side"] == "NONE":
        return None
    side = struct["side"]
    level = float(struct["level"])
    atr = float(struct["atr"])
    current = struct["bar"]
    reclaim_end = min(len(bars), idx + 1 + RECLAIM_BARS)
    inv_early = _invalidation(bars, idx + 1, reclaim_end, side, level)
    eval_end = min(len(bars), idx + 1 + EVAL_BARS)
    inv_all = _invalidation(bars, idx + 1, eval_end, side, level)
    mfe = _mfe_atr(bars, idx, eval_end, side, current["close"], atr)
    if inv_early is not None:
        label = "FALSE_BREAK"
    elif breadth_against is not None and breadth_against >= SIPHON_AGAINST:
        label = "SIPHON"
    elif _pullback_then_continue(bars, idx, side, level, atr):
        label = "PULLBACK_CONTINUATION"
    elif inv_all is None and mfe >= TREND_MFE_ATR:
        label = "TREND"
    else:
        return None
    obs_start = int(bars[idx - LOOKBACK]["start_ms"])
    obs_end = int(current["available_at_ms"])
    eval_ms = int(bars[min(eval_end, len(bars) - 1)]["available_at_ms"])
    return {
        "operational_side": side,
        "registered_level": level,
        "breakout_time_ms": int(current["available_at_ms"]),
        "invalidation_time_ms": inv_all,
        "observation_start_ms": obs_start,
        "observation_end_ms": obs_end,
        "evaluation_end_ms": eval_ms,
        "warmup_start_ms": obs_start - WARMUP_MS,
        "event_label": label,
        "atr": atr,
        "mfe_atr": round(mfe, 6),
        "breadth_against": breadth_against,
    }


def empty_windows(bars: list[dict], occupied: list[tuple[int, int]], width_bars: int = 16) -> list[dict]:
    used = list(occupied)
    out = []
    i = LOOKBACK + 1
    while i + width_bars < len(bars):
        start = int(bars[i]["start_ms"])
        end = int(bars[i + width_bars]["available_at_ms"])
        if any(start < b and a < end for a, b in used):
            i += 1
            continue
        if any(structure_at(bars, i + k) and structure_at(bars, i + k)["side"] != "NONE" for k in range(width_bars)):
            i += 1
            continue
        out.append({
            "operational_side": "NONE",
            "registered_level": None,
            "breakout_time_ms": None,
            "invalidation_time_ms": None,
            "observation_start_ms": start,
            "observation_end_ms": end,
            "evaluation_end_ms": end,
            "warmup_start_ms": start - WARMUP_MS,
            "event_label": "CHOP",
            "atr": _atr(bars, i),
            "mfe_atr": 0.0,
            "breadth_against": None,
        })
        used.append((start, end))
        i += width_bars
    return out
