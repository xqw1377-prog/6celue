"""P3.8A input provenance — source, span, gaps, hash, as-of eligibility."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pandas as pd

from engine.three_early_shadow.p36b_universe import SymbolMeta, load_symbol_metas
from engine.three_early_shadow.p38a_eligibility import (
    classify_symbol_eligibility,
    load_instrument_registry,
)

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
MS_PER_DAY = 24 * 60 * 60 * 1000
BAR_15M_MS = 15 * 60 * 1000


def _file_sha256(path: Path) -> str | None:
    if not path.exists():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _pick_parquet(symbol: str) -> tuple[Path | None, str]:
    base = symbol.replace("USDT", "").lower()
    candidates = [
        (DATA_DIR / f"{base}_futures_3m_4y.parquet", "4y"),
        (DATA_DIR / f"{base}_futures_3m_2y.parquet", "2y"),
    ]
    best = None
    best_span = -1
    best_label = ""
    for path, label in candidates:
        if not path.exists():
            continue
        try:
            df = pd.read_parquet(path, columns=["timestamp"])
            if df.empty:
                continue
            ts = pd.to_datetime(df["timestamp"])
            span = (ts.max() - ts.min()).total_seconds()
            if span > best_span:
                best_span = span
                best = path
                best_label = label
        except Exception:
            continue
    return best, best_label


def _gap_scan(bars: tuple, bar_ms: int = BAR_15M_MS) -> list[dict[str, Any]]:
    if len(bars) < 2:
        return []
    gaps = []
    prev = int(bars[0]["start_ms"])
    for b in bars[1:]:
        cur = int(b["start_ms"])
        delta = cur - prev
        if delta > bar_ms * 1.5:
            gaps.append({
                "gap_start_ms": prev + bar_ms,
                "gap_end_ms": cur,
                "missing_bars_est": int(delta // bar_ms) - 1,
            })
        prev = cur
    return gaps[:32]


def build_input_provenance(
    symbols: list[str] | None = None,
    *,
    min_history_days: int = 90,
    liquidity_window_days: int = 30,
    min_median_notional: float = 500_000.0,
    as_of_samples_ms: list[int] | None = None,
) -> dict[str, Any]:
    registry = load_instrument_registry()
    metas = load_symbol_metas(symbols)
    sym_list = symbols or sorted(metas.keys())
    rows: list[dict[str, Any]] = []

    for sym in sym_list:
        path, span_label = _pick_parquet(sym)
        meta = metas.get(sym)
        gaps = _gap_scan(meta.bars_15m) if meta else []
        row: dict[str, Any] = {
            "symbol": sym,
            "source_path": str(path) if path else None,
            "source_span_label": span_label or None,
            "file_sha256": _file_sha256(path) if path else None,
            "local_first_ms": meta.listing_start_ms if meta else None,
            "local_last_ms": meta.listing_end_ms if meta else None,
            "bar_count_15m": len(meta.bars_15m) if meta else 0,
            "gap_samples": gaps,
            "gap_count": len(gaps),
        }
        if as_of_samples_ms:
            row["as_of_eligibility_samples"] = [
                classify_symbol_eligibility(
                    sym, as_of, meta, registry,
                    min_history_days=min_history_days,
                    liquidity_window_days=liquidity_window_days,
                    min_median_notional=min_median_notional,
                )
                for as_of in as_of_samples_ms
            ]
        rows.append(row)

    payload = json.dumps(rows, sort_keys=True, default=str)
    return {
        "provenance_version": "p38a-input-provenance-v1",
        "symbols": rows,
        "bundle_sha256": hashlib.sha256(payload.encode()).hexdigest(),
    }
