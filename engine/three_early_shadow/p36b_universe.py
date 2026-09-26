"""P3.6B dynamic eligible pool — as-of only, no survivor backfill."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd

from engine.coin_registry import DEFAULT_SYMBOLS_ORDER
from engine.three_early_shadow.p36_data import (
    CORE_POOL_SYMBOLS,
    aggregate_15m,
    load_symbol_3m,
    parquet_path_longest,
    symbol_span_ms,
)

MS_PER_DAY = 24 * 60 * 60 * 1000
BAR_15M_MS = 15 * 60 * 1000
DEFAULT_MIN_HISTORY_DAYS = 90
DEFAULT_LIQUIDITY_WINDOW_DAYS = 30
DEFAULT_MIN_MEDIAN_NOTIONAL = 5_000_000.0
UNIVERSE_VERSION = "p36b-dynamic-v1-20260911"


@dataclass(frozen=True)
class SymbolMeta:
    symbol: str
    listing_start_ms: int
    listing_end_ms: int
    bars_15m: tuple[dict, ...]


def _load_meta(symbol: str) -> SymbolMeta | None:
    path = parquet_path_longest(symbol)
    if not path.exists():
        return None
    start_ms, end_ms = symbol_span_ms(symbol)
    frame = load_symbol_3m(symbol, start_ms, end_ms)
    bars = tuple(aggregate_15m(frame))
    return SymbolMeta(symbol=symbol, listing_start_ms=start_ms, listing_end_ms=end_ms, bars_15m=bars)


def load_symbol_metas(symbols: list[str] | None = None) -> dict[str, SymbolMeta]:
    out: dict[str, SymbolMeta] = {}
    for symbol in symbols or list(DEFAULT_SYMBOLS_ORDER):
        meta = _load_meta(symbol)
        if meta:
            out[symbol] = meta
    return out


def _median_notional(bars: tuple[dict, ...], as_of_ms: int, window_days: int) -> float | None:
    window_ms = window_days * MS_PER_DAY
    lo = as_of_ms - window_ms
    vals = []
    for bar in bars:
        if bar["end_ms"] > as_of_ms or bar["start_ms"] < lo:
            continue
        vals.append(float(bar["close"]) * float(bar["volume"]))
    if not vals:
        return None
    return float(pd.Series(vals).median())


def _continuity_ok(bars: tuple[dict, ...], as_of_ms: int, window_days: int) -> bool:
    window_ms = window_days * MS_PER_DAY
    lo = as_of_ms - window_ms
    seen = {int(b["start_ms"]) for b in bars if lo <= b["start_ms"] < as_of_ms}
    expected = int(window_ms // BAR_15M_MS)
    if expected <= 0:
        return True
    return len(seen) >= int(expected * 0.92)


def eligible_symbols_at(
    as_of_ms: int,
    metas: dict[str, SymbolMeta],
    *,
    min_history_days: int = DEFAULT_MIN_HISTORY_DAYS,
    liquidity_window_days: int = DEFAULT_LIQUIDITY_WINDOW_DAYS,
    min_median_notional: float = DEFAULT_MIN_MEDIAN_NOTIONAL,
) -> list[str]:
    out = []
    min_history_ms = min_history_days * MS_PER_DAY
    for symbol, meta in metas.items():
        if as_of_ms < meta.listing_start_ms + min_history_ms:
            continue
        if as_of_ms > meta.listing_end_ms:
            continue
        med = _median_notional(meta.bars_15m, as_of_ms, liquidity_window_days)
        if med is None or med < min_median_notional:
            continue
        if not _continuity_ok(meta.bars_15m, as_of_ms, liquidity_window_days):
            continue
        out.append(symbol)
    return sorted(out)


def core_pool_sync(eligible: list[str]) -> dict[str, bool]:
    return {sym: sym in eligible for sym in CORE_POOL_SYMBOLS}


def universe_snapshot(
    as_of_ms: int,
    metas: dict[str, SymbolMeta],
    *,
    min_history_days: int = DEFAULT_MIN_HISTORY_DAYS,
    liquidity_window_days: int = DEFAULT_LIQUIDITY_WINDOW_DAYS,
    min_median_notional: float = DEFAULT_MIN_MEDIAN_NOTIONAL,
) -> dict[str, Any]:
    eligible = eligible_symbols_at(
        as_of_ms,
        metas,
        min_history_days=min_history_days,
        liquidity_window_days=liquidity_window_days,
        min_median_notional=min_median_notional,
    )
    alts = [s for s in eligible if s != "BTCUSDT"]
    return {
        "as_of_ms": as_of_ms,
        "eligible_symbol_count": len(eligible),
        "eligible_symbols": eligible,
        "core_pool_sync": core_pool_sync(eligible),
        "dynamic_market_breadth": len(alts),
        "universe_version": UNIVERSE_VERSION,
    }


def summarize_universe(
    btc_bar_times: list[int],
    metas: dict[str, SymbolMeta],
    *,
    sample_every: int = 96,
) -> dict[str, Any]:
    """Sample universe eligibility along BTC 15m timeline (every ~24h by default)."""
    if not btc_bar_times:
        return {
            "universe_version": UNIVERSE_VERSION,
            "samples": [],
            "median_eligible_symbol_count": 0,
            "min_eligible_symbol_count": 0,
            "max_eligible_symbol_count": 0,
        }
    counts = []
    samples = []
    for idx, as_of in enumerate(btc_bar_times):
        if idx % sample_every != 0 and idx != len(btc_bar_times) - 1:
            continue
        snap = universe_snapshot(as_of, metas)
        counts.append(snap["eligible_symbol_count"])
        samples.append({
            "as_of_ms": as_of,
            "eligible_symbol_count": snap["eligible_symbol_count"],
            "dynamic_market_breadth": snap["dynamic_market_breadth"],
            "core_pool_sync": snap["core_pool_sync"],
        })
    return {
        "universe_version": UNIVERSE_VERSION,
        "samples": samples,
        "median_eligible_symbol_count": float(pd.Series(counts).median()) if counts else 0.0,
        "min_eligible_symbol_count": min(counts) if counts else 0,
        "max_eligible_symbol_count": max(counts) if counts else 0,
    }
