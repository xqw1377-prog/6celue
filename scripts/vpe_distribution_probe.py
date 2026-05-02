from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from exchange.binance_client import BinanceClient


DATA_DIR = ROOT / "data" / "vpe_probe"


def _ms() -> int:
    return int(time.time() * 1000)


def _quantiles(arr: np.ndarray) -> dict[str, float]:
    arr = np.asarray(arr, dtype=np.float64)
    arr = arr[np.isfinite(arr)]
    if arr.size == 0:
        return {
            "p10": float("nan"),
            "p25": float("nan"),
            "p50": float("nan"),
            "p75": float("nan"),
            "p90": float("nan"),
            "p95": float("nan"),
            "p99": float("nan"),
        }
    qs = np.nanpercentile(arr, [10, 25, 50, 75, 90, 95, 99]).tolist()
    return {
        "p10": float(qs[0]),
        "p25": float(qs[1]),
        "p50": float(qs[2]),
        "p75": float(qs[3]),
        "p90": float(qs[4]),
        "p95": float(qs[5]),
        "p99": float(qs[6]),
    }


def _pct_leq(arr: np.ndarray, x: float) -> float:
    arr = np.asarray(arr, dtype=np.float64)
    arr = arr[np.isfinite(arr)]
    if arr.size == 0:
        return float("nan")
    return float(np.mean(arr <= float(x)) * 100.0)


def _bar(a: float, b: float, width: int = 16) -> str:
    if not (np.isfinite(a) and np.isfinite(b)):
        return ""
    mx = max(a, b, 1e-12)
    la = int(round((a / mx) * width))
    lb = int(round((b / mx) * width))
    return f"BTC {'█'*la}{' '*(width-la)} | LINK {'█'*lb}{' '*(width-lb)}"


async def _fetch_1m(symbol: str, *, start_ms: int, end_ms: int) -> pl.DataFrame:
    out: list[dict] = []
    cur = int(start_ms)
    step_ms = 60_000 * 1500
    async with BinanceClient(testnet=False) as client:
        while cur < end_ms:
            end_req = min(end_ms, cur + step_ms - 1)
            batch = await client.get_klines(symbol=symbol, interval="1m", limit=1500, startTime=cur, endTime=end_req)
            if not batch:
                break
            out.extend(batch)
            last_ts = int(batch[-1]["timestamp"])
            cur = last_ts + 60_000
            await asyncio.sleep(0.05)
    if not out:
        return pl.DataFrame(schema={"timestamp": pl.Int64, "open": pl.Float64, "high": pl.Float64, "low": pl.Float64, "close": pl.Float64, "volume": pl.Float64, "quote_volume": pl.Float64})
    df = pl.DataFrame(out).select(
        [
            pl.col("timestamp").cast(pl.Int64),
            pl.col("open").cast(pl.Float64),
            pl.col("high").cast(pl.Float64),
            pl.col("low").cast(pl.Float64),
            pl.col("close").cast(pl.Float64),
            pl.col("volume").cast(pl.Float64),
            pl.col("quote_volume").cast(pl.Float64),
        ]
    )
    return df.unique(subset=["timestamp"], keep="last").sort("timestamp")


def _cache_path(symbol: str, days: int) -> Path:
    coin = symbol.upper().replace("USDT", "").lower()
    return DATA_DIR / f"{coin}_futures_1m_{days}d.parquet"


async def load_1m(symbol: str, *, days: int, refresh_hours: float, cache_only: bool) -> pl.DataFrame:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    p = _cache_path(symbol, days)
    now_ms = _ms()
    start_ms = now_ms - int(days * 24 * 3600 * 1000)
    if p.exists():
        age_h = (time.time() - p.stat().st_mtime) / 3600.0
        if cache_only or age_h <= refresh_hours:
            return pl.read_parquet(p).filter(pl.col("timestamp") >= start_ms).sort("timestamp")
    if cache_only:
        raise SystemExit(f"cache_only=1 but cache not usable: {p}")
    df = await _fetch_1m(symbol, start_ms=start_ms, end_ms=now_ms)
    if df.height:
        df.write_parquet(p)
    return df


def resample_3m(df_1m: pl.DataFrame) -> pl.DataFrame:
    if df_1m.height == 0:
        return df_1m
    df = df_1m.sort("timestamp").with_columns((pl.col("timestamp") // 180_000 * 180_000).alias("ts_3m"))
    g = df.group_by("ts_3m", maintain_order=True).agg(
        [
            pl.first("timestamp").alias("timestamp"),
            pl.first("open").alias("open"),
            pl.max("high").alias("high"),
            pl.min("low").alias("low"),
            pl.last("close").alias("close"),
            pl.sum("volume").alias("volume"),
            pl.sum("quote_volume").alias("quote_volume"),
        ]
    )
    return g.sort("timestamp")


def compute_vke(df_3m: pl.DataFrame, *, edge_thr: float) -> pl.DataFrame:
    w24 = int(float(os.environ.get("VPE_BASELINE_WINDOW", "480") or 480))
    w4h = 80
    turnover = pl.when(pl.col("quote_volume") > 0).then(pl.col("quote_volume")).otherwise(pl.col("close") * pl.col("volume"))
    disp = (pl.col("close") - pl.col("open")).abs()
    eff = disp / pl.when(turnover > 0).then(turnover).otherwise(None)
    df = df_3m.with_columns(
        [
            turnover.alias("turnover"),
            disp.alias("displacement_abs"),
            eff.alias("efficiency"),
        ]
    )
    df = df.with_columns(
        [
            pl.col("turnover").rolling_mean(window_size=w24, min_samples=w24).shift(1).alias("turnover_mean_24h"),
            pl.col("displacement_abs").rolling_mean(window_size=w24, min_samples=w24).shift(1).alias("displacement_mean_24h"),
            pl.col("efficiency").rolling_mean(window_size=w24, min_samples=w24).shift(1).alias("efficiency_mean_24h"),
            pl.col("high").rolling_max(window_size=w4h, min_samples=w4h).shift(1).alias("h_max_4h"),
            pl.col("low").rolling_min(window_size=w4h, min_samples=w4h).shift(1).alias("l_min_4h"),
        ]
    )
    df = df.with_columns(
        [
            (pl.col("turnover") / pl.col("turnover_mean_24h")).alias("v_ratio"),
            (pl.col("displacement_abs") / pl.col("displacement_mean_24h")).alias("k_ratio"),
            (pl.col("efficiency") / pl.col("efficiency_mean_24h")).alias("e_ratio"),
        ]
    )
    df = df.with_columns(
        [
            (pl.col("close") >= pl.col("h_max_4h") * (1.0 - float(edge_thr))).alias("touch_high"),
            (pl.col("close") <= pl.col("l_min_4h") * (1.0 + float(edge_thr))).alias("touch_low"),
        ]
    ).with_columns((pl.col("touch_high") | pl.col("touch_low")).alias("touch_any"))
    return df


def _extract_touch_samples(df: pl.DataFrame) -> dict[str, np.ndarray]:
    sdf = df.filter(
        pl.col("touch_any")
        & pl.col("v_ratio").is_finite()
        & pl.col("k_ratio").is_finite()
        & pl.col("e_ratio").is_finite()
    )
    return {
        "n": np.asarray([sdf.height], dtype=np.int64),
        "v_ratio": sdf.get_column("v_ratio").to_numpy(),
        "k_ratio": sdf.get_column("k_ratio").to_numpy(),
        "e_ratio": sdf.get_column("e_ratio").to_numpy(),
    }


def _fmt(x: float) -> str:
    if not np.isfinite(x):
        return "nan"
    return f"{x:.3f}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--symbols", nargs="+", default=["BTCUSDT", "LINKUSDT"])
    parser.add_argument("--edge-thr", type=float, default=float(os.environ.get("VPE_EDGE_THR", "0.006") or 0.006))
    parser.add_argument("--refresh-hours", type=float, default=6.0)
    parser.add_argument("--cache-only", action="store_true")
    parser.add_argument("--out-md", type=str, default="")
    args = parser.parse_args()

    symbols = [str(s).upper() for s in args.symbols]
    if len(symbols) < 1:
        raise SystemExit("need at least one symbol")

    days = int(args.days)
    edge_thr = float(args.edge_thr)

    hard = {
        "VPE_V_REV_MIN": float(os.environ.get("VPE_V_REV_MIN", "1.2") or 1.2),
        "VPE_K_REV_MAX": float(os.environ.get("VPE_K_REV_MAX", "0.8") or 0.8),
        "VPE_E_REV_MAX": float(os.environ.get("VPE_E_REV_MAX", "0.8") or 0.8),
        "VPE_K_TREND_MIN": float(os.environ.get("VPE_K_TREND_MIN", "1.4") or 1.4),
        "VPE_E_TREND_MIN": float(os.environ.get("VPE_E_TREND_MIN", "1.4") or 1.4),
        "VPE_V_VAC_MAX": float(os.environ.get("VPE_V_VAC_MAX", "0.7") or 0.7),
        "VPE_K_VAC_MIN": float(os.environ.get("VPE_K_VAC_MIN", "1.5") or 1.5),
        "VPE_E_VAC_MIN": float(os.environ.get("VPE_E_VAC_MIN", "1.5") or 1.5),
    }

    async def _run() -> dict[str, dict]:
        out: dict[str, dict] = {}
        for sym in symbols:
            df1 = await load_1m(sym, days=days, refresh_hours=float(args.refresh_hours), cache_only=bool(args.cache_only))
            df3 = resample_3m(df1)
            dfv = compute_vke(df3, edge_thr=edge_thr)
            samples = _extract_touch_samples(dfv)
            out[sym] = {
                "symbol": sym,
                "days": days,
                "edge_thr": edge_thr,
                "touch_n": int(samples["n"][0]),
                "quantiles": {
                    "v_ratio": _quantiles(samples["v_ratio"]),
                    "k_ratio": _quantiles(samples["k_ratio"]),
                    "e_ratio": _quantiles(samples["e_ratio"]),
                },
                "threshold_pct": {
                    "k_trend_min_pct": _pct_leq(samples["k_ratio"], hard["VPE_K_TREND_MIN"]),
                    "e_trend_min_pct": _pct_leq(samples["e_ratio"], hard["VPE_E_TREND_MIN"]),
                    "v_rev_min_pct": _pct_leq(samples["v_ratio"], hard["VPE_V_REV_MIN"]),
                    "k_rev_max_pct": _pct_leq(samples["k_ratio"], hard["VPE_K_REV_MAX"]),
                    "e_rev_max_pct": _pct_leq(samples["e_ratio"], hard["VPE_E_REV_MAX"]),
                    "v_vac_max_pct": _pct_leq(samples["v_ratio"], hard["VPE_V_VAC_MAX"]),
                    "k_vac_min_pct": _pct_leq(samples["k_ratio"], hard["VPE_K_VAC_MIN"]),
                    "e_vac_min_pct": _pct_leq(samples["e_ratio"], hard["VPE_E_VAC_MIN"]),
                },
            }
        return out

    result = asyncio.run(_run())

    lines: list[str] = []
    lines.append(f"days={days} edge_thr={edge_thr}")
    for sym in symbols:
        lines.append(f"{sym} touch_n={result[sym]['touch_n']}")
    lines.append("")
    lines.append("== Quantiles (touching 4H rails, 3m bars) ==")
    for metric in ["v_ratio", "k_ratio", "e_ratio"]:
        lines.append("")
        lines.append(f"[{metric}]")
        lines.append("| pctl | " + " | ".join(symbols) + " |")
        lines.append("|---:|" + "|".join(["---:"] * len(symbols)) + "|")
        for p in ["p10", "p25", "p50", "p75", "p90", "p95", "p99"]:
            row = [p]
            for sym in symbols:
                row.append(_fmt(float(result[sym]["quantiles"][metric][p])))
            lines.append("| " + " | ".join(row) + " |")

    lines.append("")
    lines.append("== Threshold positions (percent of samples <= threshold) ==")
    keys = [
        "k_trend_min_pct",
        "e_trend_min_pct",
        "v_rev_min_pct",
        "k_rev_max_pct",
        "e_rev_max_pct",
        "v_vac_max_pct",
        "k_vac_min_pct",
        "e_vac_min_pct",
    ]
    lines.append("| symbol | " + " | ".join(keys) + " |")
    lines.append("|---:|" + "|".join(["---:"] * len(keys)) + "|")
    for sym in symbols:
        tp = result[sym]["threshold_pct"]
        row = [sym] + [f"{float(tp.get(k) or 0.0):.3f}" for k in keys]
        lines.append("| " + " | ".join(row) + " |")
    lines.append("")
    lines.append("hard_thresholds=" + json.dumps(hard, ensure_ascii=False))

    out_text = "\n".join(lines)
    print(out_text)

    if args.out_md:
        out_path = Path(args.out_md)
        if not out_path.is_absolute():
            out_path = ROOT / out_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(out_text, encoding="utf-8")
        print(f"\nwritten: {out_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
