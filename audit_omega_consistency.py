from __future__ import annotations

import argparse
import bisect
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parent
DEFAULT_LOG = ROOT / "logs" / "trading_system.log"
DEFAULT_DATA = ROOT / "data" / "btc_futures_3m_4y.parquet"
LOG_REJECT_RE = re.compile(
    r"(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}).*?\[BTC_V5: ENTRY_REJECTED \| Reason: Omega_Below_Threshold \((?P<omega>[0-9.]+) <= (?P<threshold>[0-9.]+)\)"
)
LOG_OMEGA_NAN_RE = re.compile(
    r"(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}).*?\[BTC_V5: OMEGA_NAN \| amp_ready=(?P<amp_ready>[^ ]+) vol_total=(?P<vol_total>[0-9.eE+-]+) bar_vol=(?P<bar_vol>[0-9.eE+-]+) kappa=(?P<kappa>[0-9.eE+-]+) theoretical=(?P<theoretical>[0-9.eE+-]+) amp=(?P<amp>[0-9.eE+-]+)\]"
)


@dataclass
class RejectLog:
    ts: datetime
    omega: float
    threshold: float


@dataclass
class OmegaNanLog:
    ts: datetime
    vol_total: float
    bar_vol: float
    kappa: float
    theoretical: float
    amp: float


@dataclass
class AuditRow:
    ts: datetime
    log_omega: float
    parquet_ts: datetime
    lag_minutes: float
    amp: float
    volume: float
    kappa_incl: float
    omega_incl: float
    kappa_excl: float
    omega_excl: float


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--log", default=str(DEFAULT_LOG))
    parser.add_argument("--data", default=str(DEFAULT_DATA))
    parser.add_argument("--hours", type=float, default=1.0)
    parser.add_argument("--window", type=int, default=480)
    parser.add_argument("--limit", type=int, default=20)
    return parser.parse_args()


def _parse_dt(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")


def load_logs(log_path: Path, cutoff: datetime) -> tuple[list[RejectLog], list[OmegaNanLog]]:
    text = log_path.read_text(encoding="utf-8", errors="ignore")
    rejects: list[RejectLog] = []
    omega_nan_logs: list[OmegaNanLog] = []
    for match in LOG_REJECT_RE.finditer(text):
        ts = _parse_dt(match.group("ts"))
        if ts >= cutoff:
            rejects.append(
                RejectLog(
                    ts=ts,
                    omega=float(match.group("omega")),
                    threshold=float(match.group("threshold")),
                )
            )
    for match in LOG_OMEGA_NAN_RE.finditer(text):
        ts = _parse_dt(match.group("ts"))
        if ts >= cutoff:
            omega_nan_logs.append(
                OmegaNanLog(
                    ts=ts,
                    vol_total=float(match.group("vol_total")),
                    bar_vol=float(match.group("bar_vol")),
                    kappa=float(match.group("kappa")),
                    theoretical=float(match.group("theoretical")),
                    amp=float(match.group("amp")),
                )
            )
    return rejects, omega_nan_logs


def load_btc(data_path: Path) -> pl.DataFrame:
    df = pl.read_parquet(data_path)
    if "timestamp" not in df.columns and "open_time" in df.columns:
        df = df.rename({"open_time": "timestamp"})
    return df.select([
        pl.col("timestamp").cast(pl.Int64),
        pl.col("open").cast(pl.Float64),
        pl.col("close").cast(pl.Float64),
        pl.col("volume").cast(pl.Float64),
    ]).sort("timestamp")


def compute_rows(df: pl.DataFrame, rejects: list[RejectLog], window: int, limit: int) -> list[AuditRow]:
    if not rejects:
        return []
    ts_list = df["timestamp"].to_list()
    open_list = df["open"].to_list()
    close_list = df["close"].to_list()
    vol_list = df["volume"].to_list()
    amp_list = [abs(float(c) - float(o)) for o, c in zip(open_list, close_list)]
    rows: list[AuditRow] = []
    for item in rejects[-limit:]:
        target_ms = int(item.ts.timestamp()) * 1000
        idx = bisect.bisect_right(ts_list, target_ms) - 1
        if idx < window:
            continue
        if idx >= len(ts_list):
            continue
        matched_ts = int(ts_list[idx])
        if matched_ts > target_ms:
            continue
        lag_minutes = (target_ms - matched_ts) / 60000.0
        if lag_minutes > 5.0:
            continue
        amp = float(amp_list[idx])
        volume = float(vol_list[idx])
        amp_sum_incl = math.fsum(amp_list[idx - window + 1 : idx + 1])
        vol_sum_incl = math.fsum(float(v) for v in vol_list[idx - window + 1 : idx + 1])
        kappa_incl = amp_sum_incl / vol_sum_incl if vol_sum_incl > 0 else float("nan")
        omega_incl = amp / (volume * kappa_incl) if volume > 0 and kappa_incl > 0 else float("nan")
        amp_sum_excl = math.fsum(amp_list[idx - window : idx])
        vol_sum_excl = math.fsum(float(v) for v in vol_list[idx - window : idx])
        kappa_excl = amp_sum_excl / vol_sum_excl if vol_sum_excl > 0 else float("nan")
        omega_excl = amp / (volume * kappa_excl) if volume > 0 and kappa_excl > 0 else float("nan")
        rows.append(
            AuditRow(
                ts=item.ts,
                log_omega=item.omega,
                parquet_ts=datetime.fromtimestamp(matched_ts / 1000),
                lag_minutes=lag_minutes,
                amp=amp,
                volume=volume,
                kappa_incl=kappa_incl,
                omega_incl=omega_incl,
                kappa_excl=kappa_excl,
                omega_excl=omega_excl,
            )
        )
    return rows


def main() -> None:
    args = parse_args()
    log_path = Path(args.log)
    data_path = Path(args.data)
    cutoff = datetime.now() - timedelta(hours=float(args.hours))
    rejects, omega_nan_logs = load_logs(log_path, cutoff)
    df = load_btc(data_path)
    rows = compute_rows(df, rejects, window=int(args.window), limit=int(args.limit))
    parquet_min_ts = int(df["timestamp"][0])
    parquet_max_ts = int(df["timestamp"][-1])

    print(f"[AuditWindow] since={cutoff.strftime('%Y-%m-%d %H:%M:%S')} hours={args.hours}")
    print(
        f"[ParquetCoverage] min={datetime.fromtimestamp(parquet_min_ts / 1000):%Y-%m-%d %H:%M:%S} "
        f"max={datetime.fromtimestamp(parquet_max_ts / 1000):%Y-%m-%d %H:%M:%S} rows={df.height}"
    )
    print(f"[BTCRejectLogs] count={len(rejects)}")
    for item in rejects[-10:]:
        print(f"  {item.ts:%Y-%m-%d %H:%M:%S} | log_omega={item.omega:.4f} | threshold={item.threshold:.4f}")

    print(f"[BTCOmegaNanLogs] count={len(omega_nan_logs)}")
    for item in omega_nan_logs[-10:]:
        print(
            f"  {item.ts:%Y-%m-%d %H:%M:%S} | log_kappa={item.kappa:.10f} | vol_total={item.vol_total:.4f} | "
            f"bar_vol={item.bar_vol:.4f} | theoretical={item.theoretical:.10f} | amp={item.amp:.10f}"
        )

    print(f"[ManualComparison] rows={len(rows)}")
    for row in rows:
        print(
            f"  log_ts={row.ts:%Y-%m-%d %H:%M:%S} | parquet_ts={row.parquet_ts:%Y-%m-%d %H:%M:%S} | "
            f"lag_min={row.lag_minutes:.2f} | "
            f"log_omega={row.log_omega:.4f} | omega_incl={row.omega_incl:.4f} | omega_excl={row.omega_excl:.4f} | "
            f"kappa_incl={row.kappa_incl:.10f} | kappa_excl={row.kappa_excl:.10f} | amp={row.amp:.4f} | volume={row.volume:.4f}"
        )

    if rows:
        incl_err = sum(abs(r.log_omega - r.omega_incl) for r in rows) / len(rows)
        excl_err = sum(abs(r.log_omega - r.omega_excl) for r in rows) / len(rows)
        print(f"[AvgAbsError] incl_current={incl_err:.6f} excl_current={excl_err:.6f}")
        better = "incl_current" if incl_err < excl_err else "excl_current"
        print(f"[BestMatch] {better}")

    print("[FloatCompensation] RollingBuffer only recomputes sum every 10000 pushes; with a 480-window this should have negligible effect versus logical window choice.")


if __name__ == "__main__":
    main()
