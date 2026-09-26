"""因子库 Parquet 读写与增量合并。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from engine.kline_factor_library.constants import FACTOR_DATA_DIR, FEATURE_COLUMNS
from engine.strategy_chain_automation import coin_to_symbol


def factor_path_for_coin(coin: str) -> Path:
    c = str(coin or "").upper().strip()
    FACTOR_DATA_DIR.mkdir(parents=True, exist_ok=True)
    return FACTOR_DATA_DIR / f"{c.lower()}_3m_factor_library.parquet"


def read_factor_meta(coin: str) -> dict[str, Any]:
    path = factor_path_for_coin(coin)
    if not path.exists():
        return {"coin": coin, "rows": 0, "max_timestamp": None, "path": str(path)}
    try:
        df = pl.read_parquet(path, columns=["timestamp"])
        if df.is_empty():
            return {"coin": coin, "rows": 0, "max_timestamp": None, "path": str(path)}
        mx = int(df["timestamp"].max())
        return {"coin": coin, "rows": int(df.height), "max_timestamp": mx, "path": str(path)}
    except Exception as e:
        return {"coin": coin, "rows": 0, "max_timestamp": None, "path": str(path), "error": str(e)}


def arrays_to_frame(coin: str, feat: dict[str, np.ndarray], labels: dict[str, np.ndarray]) -> pl.DataFrame:
    n = len(feat["timestamp"])
    data: dict[str, Any] = {
        "coin": [coin] * n,
        "symbol": [coin_to_symbol(coin)] * n,
    }
    for k, arr in feat.items():
        data[k] = arr
    for k, arr in labels.items():
        data[k] = arr
    return pl.DataFrame(data)


def merge_and_write(coin: str, new_df: pl.DataFrame, *, min_ts_exclusive: int | None = None) -> dict[str, Any]:
    path = factor_path_for_coin(coin)
    if min_ts_exclusive is not None:
        new_df = new_df.filter(pl.col("timestamp") > int(min_ts_exclusive))

    if new_df.is_empty():
        meta = read_factor_meta(coin)
        meta["new_rows"] = 0
        return meta

    if path.exists():
        try:
            old = pl.read_parquet(path)
            merged = pl.concat([old, new_df], how="vertical_relaxed")
            merged = merged.unique(subset=["timestamp"], keep="last").sort("timestamp")
        except Exception:
            merged = new_df.unique(subset=["timestamp"], keep="last").sort("timestamp")
    else:
        merged = new_df.unique(subset=["timestamp"], keep="last").sort("timestamp")

    path.parent.mkdir(parents=True, exist_ok=True)
    merged.write_parquet(path)

    return {
        "coin": coin,
        "path": str(path),
        "rows": int(merged.height),
        "new_rows": int(new_df.height),
        "max_timestamp": int(merged["timestamp"].max()),
        "columns": int(len(merged.columns)),
    }


def sample_tail(coin: str, limit: int = 5) -> pl.DataFrame | None:
    path = factor_path_for_coin(coin)
    if not path.exists():
        return None
    df = pl.read_parquet(path)
    if df.is_empty():
        return df
    cols = [c for c in FEATURE_COLUMNS if c in df.columns]
    extra = [c for c in df.columns if c.startswith(("fwd_", "mfe_", "mae_", "oracle_", "label_trend", "long_hit", "short_hit"))]
    show = cols + extra[:6]
    return df.select(show).tail(limit)
