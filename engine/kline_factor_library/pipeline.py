"""24 币因子库日更编排：增量回算特征 + 上帝视角标签。"""
from __future__ import annotations

import asyncio
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl

from engine.kline_factor_library.constants import DEFAULT_LOOKBACK_BARS, GOD_HORIZONS, LIBRARY_VERSION, OUTPUT_DIR
from engine.kline_factor_library.features import build_feature_arrays
from engine.kline_factor_library.god_labels import build_god_label_arrays
from engine.kline_factor_library.store import arrays_to_frame, merge_and_write, read_factor_meta
from engine.strategy_chain_automation import RUN24_COINS, coin_to_symbol, write_latest
from run_v5 import COIN_MAP, load_data

ROOT = Path(__file__).resolve().parents[2]


def _kline_path(coin: str) -> Path:
    if coin not in COIN_MAP:
        raise KeyError(f"COIN_MAP 无 {coin}")
    return ROOT / "data" / COIN_MAP[coin][1]


def run_single_coin(
    coin: str,
    *,
    incremental: bool = True,
    lookback_bars: int = DEFAULT_LOOKBACK_BARS,
    full_rebuild: bool = False,
) -> dict[str, Any]:
    t0 = time.time()
    coin = str(coin or "").upper().strip()
    meta_before = read_factor_meta(coin)
    kline_path = _kline_path(coin)
    if not kline_path.exists():
        auto_sync = str(__import__("os").environ.get("V5_FACTOR_LIBRARY_AUTO_SYNC", "1") or "1").strip().lower() in {
            "1", "true", "yes", "y", "on",
        }
        if auto_sync:
            try:
                from engine.strategy_chain_automation import coin_to_symbol
                from fetch_coin_data import sync_backtest_data

                sym = coin_to_symbol(coin)
                asyncio.run(
                    sync_backtest_data(
                        [sym],
                        interval="3m",
                        years=4,
                        min_fresh_hours=0.0,
                        retention_years=1.0,
                        force_full=False,
                    )
                )
            except Exception:
                pass
        if not kline_path.exists():
            return {
                "coin": coin,
                "ok": False,
                "error": f"kline_missing: {kline_path}",
                "elapsed_sec": round(time.time() - t0, 2),
            }

    try:
        df = load_data(coin)
        if df.is_empty():
            return {"coin": coin, "ok": False, "error": "empty_kline", "elapsed_sec": round(time.time() - t0, 2)}

        df = df.sort("timestamp")
        max_ts_before = meta_before.get("max_timestamp")
        slice_start_idx = 0
        if incremental and (not full_rebuild) and max_ts_before is not None:
            ts_arr = df["timestamp"].to_numpy()
            idxs = (ts_arr > int(max_ts_before) - 1).nonzero()[0]
            if len(idxs) == 0:
                return {
                    "coin": coin,
                    "ok": True,
                    "skipped": True,
                    "reason": "no_new_bars",
                    "rows": meta_before.get("rows", 0),
                    "elapsed_sec": round(time.time() - t0, 2),
                }
            slice_start_idx = max(0, int(idxs[0]) - int(lookback_bars))
            df = df.slice(slice_start_idx, df.height - slice_start_idx)

        feat = build_feature_arrays(df)
        labels = build_god_label_arrays(
            feat["close"],
            feat["high"],
            feat["low"],
            feat["atr"],
            horizons=GOD_HORIZONS,
        )
        frame = arrays_to_frame(coin, feat, labels)
        frame = frame.unique(subset=["timestamp"], keep="last").sort("timestamp")

        if full_rebuild or max_ts_before is None:
            from engine.kline_factor_library.store import factor_path_for_coin

            p = factor_path_for_coin(coin)
            p.parent.mkdir(parents=True, exist_ok=True)
            frame.write_parquet(p)
            path = {
                "coin": coin,
                "path": str(p),
                "rows": int(frame.height),
                "new_rows": int(frame.height),
                "max_timestamp": int(frame["timestamp"].max()),
                "columns": int(len(frame.columns)),
            }
        else:
            path = merge_and_write(coin, frame, min_ts_exclusive=int(max_ts_before))

        kline_max = int(df["timestamp"].max())
        return {
            "coin": coin,
            "symbol": coin_to_symbol(coin),
            "ok": True,
            "skipped": False,
            "kline_path": str(kline_path),
            "kline_max_timestamp": kline_max,
            "rows_before": int(meta_before.get("rows") or 0),
            "rows_after": int(path.get("rows") or 0),
            "new_rows": int(path.get("new_rows") or 0),
            "columns": int(path.get("columns") or len(frame.columns)),
            "factor_path": path.get("path"),
            "max_timestamp": path.get("max_timestamp"),
            "elapsed_sec": round(time.time() - t0, 2),
        }
    except Exception as e:
        return {
            "coin": coin,
            "ok": False,
            "error": str(e),
            "traceback": traceback.format_exc(limit=6),
            "elapsed_sec": round(time.time() - t0, 2),
        }


def run_run24(
    *,
    coins: list[str] | None = None,
    incremental: bool = True,
    lookback_bars: int = DEFAULT_LOOKBACK_BARS,
    full_rebuild: bool = False,
) -> dict[str, Any]:
    t0 = time.time()
    pool = [str(c).upper() for c in (coins or RUN24_COINS) if c]
    results: list[dict[str, Any]] = []
    ok_n = 0
    new_bars = 0
    for coin in pool:
        r = run_single_coin(
            coin,
            incremental=incremental,
            lookback_bars=lookback_bars,
            full_rebuild=full_rebuild,
        )
        results.append(r)
        if r.get("ok"):
            ok_n += 1
            new_bars += int(r.get("new_rows") or 0)

    ok_all = ok_n == len(pool)
    label_cols = len(GOD_HORIZONS) * 14
    payload: dict[str, Any] = {
        "generated_at_utc": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "task": "kline_factor_library_daily",
        "library_version": LIBRARY_VERSION,
        "incremental": incremental and (not full_rebuild),
        "full_rebuild": full_rebuild,
        "coin_count": len(pool),
        "ok_count": ok_n,
        "ok": ok_all,
        "new_rows_total": new_bars,
        "feature_columns": 33,
        "god_label_columns_per_horizon": 14,
        "god_horizons_bars": list(GOD_HORIZONS),
        "god_horizons_note": "3m bars: 20≈1h, 80≈4h, 240≈12h, 480≈24h",
        "total_label_columns": label_cols,
        "data_dir": str(ROOT / "data" / "factor_library"),
        "elapsed_sec": round(time.time() - t0, 1),
        "coins": results,
    }
    write_latest(OUTPUT_DIR, payload)
    return payload
