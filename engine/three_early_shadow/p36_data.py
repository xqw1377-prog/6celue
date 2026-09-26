"""Load causal 3m slices from local parquets. DELAY_ASSUMPTION_REPLAY only."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from engine.coin_registry import DEFAULT_SYMBOLS_ORDER, symbol_to_coin
from engine.three_early_shadow.p3_diagnostic import CrossMarketBar

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
ASSUMED_DELAY_MS = 1000
INTERSECTION_START_MS = 1_750_000_000_000  # filled at runtime from data
BAR_3M_MS = 3 * 60 * 1000
BAR_15M_MS = 15 * 60 * 1000
CORE_POOL_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT")
PARQUET_SUFFIXES = ("4y", "2y")


def parquet_candidates(symbol: str) -> list[Path]:
    coin = symbol_to_coin(symbol).lower()
    return [DATA / f"{coin}_futures_3m_{suffix}.parquet" for suffix in PARQUET_SUFFIXES]


def parquet_path(symbol: str) -> Path:
    return parquet_path_longest(symbol)


def parquet_path_longest(symbol: str) -> Path:
    best: Path | None = None
    best_span = -1
    for path in parquet_candidates(symbol):
        if not path.exists():
            continue
        frame = pd.read_parquet(path, columns=["timestamp", "close_time"])
        span = int(frame["close_time"].max()) - int(frame["timestamp"].min())
        if span > best_span:
            best_span = span
            best = path
    if best is None:
        return DATA / f"{symbol_to_coin(symbol).lower()}_futures_3m_4y.parquet"
    return best


def symbol_span_ms(symbol: str) -> tuple[int, int]:
    path = parquet_path_longest(symbol)
    frame = pd.read_parquet(path, columns=["timestamp", "close_time"])
    return int(frame["timestamp"].min()), int(frame["close_time"].max())


def intersection_span(symbols: list[str] | None = None) -> tuple[int, int]:
    pool = symbols or list(DEFAULT_SYMBOLS_ORDER)
    starts, ends = [], []
    for symbol in pool:
        path = parquet_path(symbol)
        frame = pd.read_parquet(path, columns=["timestamp", "close_time"])
        starts.append(int(frame["timestamp"].min()))
        ends.append(int(frame["close_time"].max()))
    return max(starts), min(ends)


def extended_btc_span() -> tuple[int, int]:
    return symbol_span_ms("BTCUSDT")


def load_symbol_3m(symbol: str, start_ms: int, end_ms: int) -> pd.DataFrame:
    frame = pd.read_parquet(
        parquet_path(symbol),
        columns=["timestamp", "open", "high", "low", "close", "volume", "close_time"],
    )
    cut = frame[(frame["timestamp"] >= start_ms) & (frame["close_time"] <= end_ms)].copy()
    cut.sort_values("timestamp", inplace=True)
    return cut


def to_cross_bars(symbol: str, frame: pd.DataFrame) -> tuple[CrossMarketBar, ...]:
    rows = []
    for row in frame.itertuples(index=False):
        rows.append(
            CrossMarketBar(
                symbol=symbol,
                open_time_ms=int(row.timestamp),
                close_time_ms=int(row.close_time),
                arrival_time_ms=int(row.close_time) + ASSUMED_DELAY_MS,
                open=float(row.open),
                high=float(row.high),
                low=float(row.low),
                close=float(row.close),
                volume=float(row.volume),
            )
        )
    return tuple(rows)


def aggregate_15m(frame: pd.DataFrame) -> list[dict]:
    if frame.empty:
        return []
    out = []
    grouped: dict[int, list] = {}
    for row in frame.itertuples(index=False):
        start = (int(row.timestamp) // BAR_15M_MS) * BAR_15M_MS
        grouped.setdefault(start, []).append(row)
    for start in sorted(grouped):
        chunk = grouped[start]
        end = start + BAR_15M_MS
        complete = (
            len(chunk) == 5
            and int(chunk[0].timestamp) == start
            and int(chunk[-1].timestamp) == end - BAR_3M_MS
        )
        if not complete:
            continue
        out.append({
            "start_ms": start,
            "end_ms": end,
            "available_at_ms": int(chunk[-1].close_time) + ASSUMED_DELAY_MS,
            "open": float(chunk[0].open),
            "high": max(float(r.high) for r in chunk),
            "low": min(float(r.low) for r in chunk),
            "close": float(chunk[-1].close),
            "volume": sum(float(r.volume) for r in chunk),
        })
    return out
