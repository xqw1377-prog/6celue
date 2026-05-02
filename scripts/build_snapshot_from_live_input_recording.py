#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _parse_iso_utc(s: str) -> int:
    raw = str(s).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _iter_utc_dates(start_ms: int, end_ms: int) -> list[str]:
    if end_ms <= start_ms:
        return []
    start_dt = datetime.fromtimestamp(start_ms / 1000.0, tz=timezone.utc).date()
    end_dt = datetime.fromtimestamp((end_ms - 1) / 1000.0, tz=timezone.utc).date()
    out: list[str] = []
    d = start_dt
    while d <= end_dt:
        out.append(d.isoformat())
        d = d + timedelta(days=1)
    return out


def _safe_float(x: Any) -> float:
    try:
        return float(x)
    except Exception:
        return 0.0


def _safe_int(x: Any) -> int:
    try:
        return int(float(x))
    except Exception:
        return 0


def _write_snapshot_for_symbol(
    *,
    symbol: str,
    input_files: list[Path],
    out_path: Path,
    start_ms: int,
    end_ms: int,
) -> int:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    last_ts = -1
    with open(out_path, "w", encoding="utf-8") as fo:
        for fp in input_files:
            if not fp.exists():
                continue
            with open(fp, "r", encoding="utf-8") as fi:
                for ln in fi:
                    s = ln.strip()
                    if not s:
                        continue
                    try:
                        o = json.loads(s)
                    except Exception:
                        continue
                    sym = str(o.get("symbol") or "").upper().strip()
                    if sym and sym != symbol:
                        continue
                    ts = _safe_int(o.get("kline_start_ms", o.get("timestamp")))
                    if ts <= 0:
                        continue
                    if not (start_ms <= ts < end_ms):
                        continue
                    if ts == last_ts:
                        continue
                    last_ts = ts
                    payload = {
                        "event_type": "bar",
                        "symbol": symbol,
                        "timestamp": int(ts),
                        "open": _safe_float(o.get("open")),
                        "high": _safe_float(o.get("high")),
                        "low": _safe_float(o.get("low")),
                        "close": _safe_float(o.get("close")),
                        "volume": _safe_float(o.get("volume")),
                        "close_time": _safe_int(o.get("kline_close_ms", o.get("close_time", 0))),
                        "source": str(o.get("source") or "live_input_recording"),
                    }
                    fo.write(json.dumps(payload, ensure_ascii=False) + "\n")
                    written += 1
    return written


def main() -> None:
    ap = argparse.ArgumentParser(description="Build a replay snapshot dir from outputs/live_input_recording/<UTC_DATE>/*.jsonl")
    ap.add_argument("--window-start-utc", required=True)
    ap.add_argument("--window-end-utc", required=True)
    ap.add_argument("--warmup-bars", type=int, default=240)
    ap.add_argument("--recording-root", type=str, default=str(ROOT / "outputs" / "live_input_recording"))
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()

    start_ms = _parse_iso_utc(args.window_start_utc)
    end_ms = _parse_iso_utc(args.window_end_utc)
    warmup_bars = int(args.warmup_bars or 0)
    warmup_start_ms = start_ms - max(0, warmup_bars) * 180_000

    rec_root = Path(str(args.recording_root).strip())
    out_dir = Path(str(args.out_dir).strip())
    if not out_dir.is_absolute():
        out_dir = ROOT / out_dir
    bars_dir = out_dir / "bars"
    bars_dir.mkdir(parents=True, exist_ok=True)

    dates = _iter_utc_dates(warmup_start_ms, end_ms)
    input_dirs = [rec_root / d for d in dates if (rec_root / d).exists()]
    if not input_dirs:
        raise SystemExit(f"no input dirs under {rec_root} for dates={dates}")

    symbols: set[str] = set()
    for d in input_dirs:
        for f in d.glob("*.jsonl"):
            sym = str(f.stem or "").upper().strip()
            if sym and sym.endswith("USDT"):
                symbols.add(sym)
    if not symbols:
        raise SystemExit(f"no symbol jsonl found under: {input_dirs}")

    rows: list[dict[str, Any]] = []
    for sym in sorted(symbols):
        src_files = [d / f"{sym}.jsonl" for d in input_dirs]
        n = _write_snapshot_for_symbol(symbol=sym, input_files=src_files, out_path=bars_dir / f"{sym}.jsonl", start_ms=warmup_start_ms, end_ms=end_ms)
        rows.append({"symbol": sym, "rows": n})

    manifest = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "recording_root": str(rec_root),
        "input_dates": dates,
        "warmup_bars": warmup_bars,
        "warmup_start_utc": datetime.fromtimestamp(warmup_start_ms / 1000.0, tz=timezone.utc).isoformat(),
        "window_start_utc": datetime.fromtimestamp(start_ms / 1000.0, tz=timezone.utc).isoformat(),
        "window_end_utc": datetime.fromtimestamp(end_ms / 1000.0, tz=timezone.utc).isoformat(),
        "symbols": sorted(symbols),
        "rows": rows,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(str(out_dir))


if __name__ == "__main__":
    main()

