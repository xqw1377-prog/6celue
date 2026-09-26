"""Read-only 3m parquet access. Never writes; never imports engine.live."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parents[2]
BAR_3M_MS = 180_000
CN_OFFSET_MS = 8 * 3600 * 1000


def data_dir(override: Path | None = None) -> Path:
    if override is not None:
        return Path(override).expanduser().resolve()
    env = os.environ.get("IQTA_MAPS_DATA_DIR", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return (_REPO / "data").resolve()


def symbol_to_coin(symbol: str) -> str:
    s = str(symbol or "").upper().strip()
    if s.endswith("USDT"):
        return s[:-4]
    return s


def parquet_path(symbol: str, *, data_root: Path | None = None) -> Path | None:
    root = data_dir(data_root)
    coin = symbol_to_coin(symbol).lower()
    for name in (f"{coin}_futures_3m_4y.parquet", f"{coin}_futures_3m_2y.parquet"):
        p = root / name
        if p.is_file():
            return p
    return None


def cn_day_id(ts_ms: int) -> int:
    return int((int(ts_ms) + CN_OFFSET_MS) // 86_400_000)


def cn_day_iso(day_id: int) -> str:
    from datetime import datetime, timedelta, timezone

    midnight_ms = int(day_id) * 86_400_000 - CN_OFFSET_MS
    return datetime.fromtimestamp(midnight_ms / 1000, tz=timezone(timedelta(hours=8))).strftime("%Y-%m-%d")


def _scan(path: Path):
    import polars as pl

    return pl.scan_parquet(str(path)).select(
        ["timestamp", "open", "high", "low", "close", "volume"]
    )


def parquet_span(symbol: str, *, data_root: Path | None = None) -> dict[str, Any]:
    path = parquet_path(symbol, data_root=data_root)
    if path is None:
        return {"exists": False, "path": None, "min_ms": None, "max_ms": None, "n": 0}
    import polars as pl

    stats = (
        _scan(path)
        .select(
            pl.col("timestamp").min().alias("mn"),
            pl.col("timestamp").max().alias("mx"),
            pl.len().alias("n"),
        )
        .collect()
    )
    return {
        "exists": True,
        "path": str(path),
        "min_ms": int(stats["mn"][0]) if stats["mn"][0] is not None else None,
        "max_ms": int(stats["mx"][0]) if stats["mx"][0] is not None else None,
        "n": int(stats["n"][0]),
    }


def load_3m_range(
    symbol: str,
    start_ms: int,
    end_ms: int,
    *,
    data_root: Path | None = None,
) -> list[dict[str, Any]]:
    path = parquet_path(symbol, data_root=data_root)
    if path is None:
        return []
    import polars as pl

    df = (
        _scan(path)
        .filter((pl.col("timestamp") >= int(start_ms)) & (pl.col("timestamp") <= int(end_ms)))
        .sort("timestamp")
        .collect()
    )
    if df.is_empty():
        return []
    return df.to_dicts()


def bar_at_or_after(
    symbol: str,
    ts_ms: int,
    *,
    data_root: Path | None = None,
) -> dict[str, Any] | None:
    path = parquet_path(symbol, data_root=data_root)
    if path is None:
        return None
    import polars as pl

    df = (
        _scan(path)
        .filter(pl.col("timestamp") >= int(ts_ms))
        .sort("timestamp")
        .head(1)
        .collect()
    )
    if df.is_empty():
        return None
    return df.to_dicts()[0]


def bar_at_or_before(
    symbol: str,
    ts_ms: int,
    *,
    data_root: Path | None = None,
) -> dict[str, Any] | None:
    path = parquet_path(symbol, data_root=data_root)
    if path is None:
        return None
    import polars as pl

    df = (
        _scan(path)
        .filter(pl.col("timestamp") <= int(ts_ms))
        .sort("timestamp")
        .tail(1)
        .collect()
    )
    if df.is_empty():
        return None
    return df.to_dicts()[0]
