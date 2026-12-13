"""Research-only 1m cross-sectional strength matrix versus BTC.

This module records synchronized, fully closed Binance 1m bars.  It never
grants, vetoes, sizes, closes, or otherwise participates in a trade decision.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import statistics
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from engine.coin_registry import default_symbols_usdt

logger = logging.getLogger(__name__)

BAR_MS = 60_000
BTC_SYMBOL = "BTCUSDT"
WINDOWS: dict[str, int] = {
    "1m": 1,
    "3m": 3,
    "15m": 15,
    "1h": 60,
    "4h": 240,
}
SCHEMA = "relative_btc_matrix_1m_v1"
_KEEP_BARS = 360


def research_universe() -> tuple[str, list[str]]:
    """Return benchmark and registry-driven trade symbols (BTC excluded)."""
    registered = [str(s).upper() for s in default_symbols_usdt(only_with_config=True)]
    trade = [s for s in registered if s != BTC_SYMBOL]
    return BTC_SYMBOL, trade


def _finite(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _median(values: list[float]) -> float | None:
    vals = [float(v) for v in values if math.isfinite(float(v)) and float(v) >= 0]
    return float(statistics.median(vals)) if vals else None


def _beta(xs: list[float], ys: list[float]) -> float | None:
    n = min(len(xs), len(ys))
    if n < 20:
        return None
    a, b = xs[-n:], ys[-n:]
    mx, my = sum(a) / n, sum(b) / n
    var = sum((v - mx) ** 2 for v in a)
    if var <= 1e-18:
        return None
    value = sum((x - mx) * (y - my) for x, y in zip(a, b)) / var
    return float(value) if math.isfinite(value) else None


class RelativeBtcMatrix:
    def __init__(self, *, trade_symbols: list[str] | None = None) -> None:
        benchmark, registry_trade = research_universe()
        self.benchmark = benchmark
        self.trade_symbols = list(trade_symbols or registry_trade)
        self.trade_symbols = [
            str(s).upper() for s in self.trade_symbols if str(s).upper() != benchmark
        ]
        self._bars: dict[str, deque[dict[str, Any]]] = {
            symbol: deque(maxlen=_KEEP_BARS)
            for symbol in [benchmark, *self.trade_symbols]
        }

    @property
    def symbols(self) -> list[str]:
        return [self.benchmark, *self.trade_symbols]

    def bar_count(self, symbol: str) -> int:
        return len(self._bars.get(str(symbol or "").upper(), ()))

    def fetch_limit(self, symbol: str, *, boot: bool = False) -> int:
        return 300 if boot or self.bar_count(symbol) < 241 else 3

    def ingest(self, symbol: str, rows: list[dict[str, Any]]) -> int:
        sym = str(symbol or "").upper()
        if sym not in self._bars:
            return 0
        merged = {
            int(row.get("timestamp", 0) or 0): dict(row)
            for row in self._bars[sym]
            if int(row.get("timestamp", 0) or 0) > 0
        }
        for raw in rows or []:
            try:
                ts = int(raw.get("timestamp", 0) or 0)
                close = float(raw.get("close", 0.0) or 0.0)
                close_time = int(raw.get("close_time", 0) or 0)
            except (TypeError, ValueError):
                continue
            if ts <= 0 or close <= 0 or close_time <= 0:
                continue
            merged[ts] = {
                "timestamp": ts,
                "close_time": close_time,
                "close": close,
                "quote_volume": float(raw.get("quote_volume", 0.0) or 0.0),
            }
        ordered = [merged[k] for k in sorted(merged)[-_KEEP_BARS:]]
        self._bars[sym] = deque(ordered, maxlen=_KEEP_BARS)
        return len(ordered)

    def _map(self, symbol: str) -> dict[int, dict[str, Any]]:
        return {
            int(row["timestamp"]): row
            for row in self._bars.get(symbol, ())
            if int(row.get("timestamp", 0) or 0) > 0
        }

    def _returns(self, symbol: str, target_ms: int) -> dict[str, float | None]:
        rows = self._map(symbol)
        end = rows.get(int(target_ms))
        out: dict[str, float | None] = {}
        for name, bars in WINDOWS.items():
            start = rows.get(int(target_ms) - bars * BAR_MS)
            if not end or not start:
                out[name] = None
                continue
            p0, p1 = _finite(start.get("close")), _finite(end.get("close"))
            out[name] = ((p1 / p0 - 1.0) * 100.0) if p0 and p1 else None
        return out

    def _one_min_returns(self, symbol: str, target_ms: int, n: int = 60) -> list[float]:
        rows = self._map(symbol)
        out: list[float] = []
        for i in range(n, 0, -1):
            t1 = int(target_ms) - (i - 1) * BAR_MS
            t0 = t1 - BAR_MS
            p0 = _finite((rows.get(t0) or {}).get("close"))
            p1 = _finite((rows.get(t1) or {}).get("close"))
            if p0 and p1:
                out.append(p1 / p0 - 1.0)
        return out

    def _relative_at(self, symbol: str, target_ms: int) -> dict[str, float | None]:
        coin = self._returns(symbol, target_ms)
        btc = self._returns(self.benchmark, target_ms)
        return {
            name: (
                float(coin[name]) - float(btc[name])
                if coin.get(name) is not None and btc.get(name) is not None
                else None
            )
            for name in WINDOWS
        }

    def _ranks_at(self, target_ms: int) -> dict[str, dict[str, int]]:
        ranks: dict[str, dict[str, int]] = {s: {} for s in self.trade_symbols}
        for window in WINDOWS:
            values: list[tuple[str, float]] = []
            for symbol in self.trade_symbols:
                value = self._relative_at(symbol, target_ms).get(window)
                if value is not None:
                    values.append((symbol, float(value)))
            values.sort(key=lambda item: (-item[1], item[0]))
            for idx, (symbol, _value) in enumerate(values, start=1):
                ranks[symbol][window] = idx
        return ranks

    def _volume_multiple(self, symbol: str, target_ms: int) -> float | None:
        rows = self._map(symbol)
        current = _finite((rows.get(target_ms) or {}).get("quote_volume"))
        history = [
            _finite((rows.get(target_ms - i * BAR_MS) or {}).get("quote_volume"))
            for i in range(1, 61)
        ]
        baseline = _median([v for v in history if v is not None])
        if current is None or baseline is None or baseline <= 0:
            return None
        return current / baseline

    def _quality(self, symbol: str, target_ms: int, now_ms: int) -> dict[str, Any]:
        rows = self._map(symbol)
        row = rows.get(target_ms)
        missing = [
            name for name, bars in WINDOWS.items()
            if target_ms - bars * BAR_MS not in rows
        ]
        gaps = sum(
            1 for i in range(241)
            if target_ms - i * BAR_MS not in rows
        )
        close_time = int((row or {}).get("close_time", 0) or 0)
        age = max(0, int(now_ms) - close_time) if close_time else None
        status = "MISSING" if row is None else ("PARTIAL" if missing or gaps else "OK")
        return {
            "status": status,
            "bar_open_ms": int(target_ms),
            "close_time_ms": close_time or None,
            "age_ms": age,
            "missing_windows": missing,
            "gap_count_4h": int(gaps),
        }

    def _extension(self, symbol: str, target_ms: int) -> str:
        ret15 = self._returns(symbol, target_ms).get("15m")
        minute = self._one_min_returns(symbol, target_ms, 60)
        if ret15 is None or len(minute) < 20:
            return "UNKNOWN"
        sigma = statistics.pstdev(minute)
        threshold = max(0.015, 2.0 * sigma * math.sqrt(15.0)) * 100.0
        if float(ret15) >= threshold:
            return "EXTENDED_UP"
        if float(ret15) <= -threshold:
            return "EXTENDED_DOWN"
        return "NORMAL"

    @staticmethod
    def _label(coin_15m: float | None, btc_15m: float | None, rel_15m: float | None) -> str:
        if coin_15m is None or btc_15m is None or rel_15m is None:
            return "UNKNOWN"
        if rel_15m > 0:
            return "RESILIENT" if btc_15m < 0 else "LEADING"
        if rel_15m < 0:
            return "LAGGING" if btc_15m > 0 else "LEADING_DOWN"
        return "NEUTRAL"

    def build_frame(
        self,
        *,
        target_ms: int,
        now_ms: int | None = None,
        anchor_ms: int | None = None,
    ) -> dict[str, Any]:
        now = int(now_ms or time.time() * 1000)
        target = int(target_ms)
        btc_returns = self._returns(self.benchmark, target)
        ranks = self._ranks_at(target)
        prior_ranks = self._ranks_at(target - BAR_MS)
        rows: list[dict[str, Any]] = []
        for symbol in self.trade_symbols:
            coin_returns = self._returns(symbol, target)
            relative = self._relative_at(symbol, target)
            prior_relative = self._relative_at(symbol, target - BAR_MS)
            delta = {
                name: (
                    float(relative[name]) - float(prior_relative[name])
                    if relative.get(name) is not None and prior_relative.get(name) is not None
                    else None
                )
                for name in WINDOWS
            }
            rank_change = {
                name: (
                    int(prior_ranks[symbol][name]) - int(ranks[symbol][name])
                    if name in ranks[symbol] and name in prior_ranks[symbol]
                    else None
                )
                for name in WINDOWS
            }
            beta = _beta(
                self._one_min_returns(self.benchmark, target, 120),
                self._one_min_returns(symbol, target, 120),
            )
            beta_adjusted = (
                float(coin_returns["1h"]) - float(beta) * float(btc_returns["1h"])
                if beta is not None
                and coin_returns.get("1h") is not None
                and btc_returns.get("1h") is not None
                else None
            )
            fixed_relative = None
            if anchor_ms and anchor_ms < target:
                sym_map, btc_map = self._map(symbol), self._map(self.benchmark)
                c0, c1 = sym_map.get(anchor_ms), sym_map.get(target)
                b0, b1 = btc_map.get(anchor_ms), btc_map.get(target)
                if c0 and c1 and b0 and b1:
                    cr = float(c1["close"]) / float(c0["close"]) - 1.0
                    br = float(b1["close"]) / float(b0["close"]) - 1.0
                    fixed_relative = (cr - br) * 100.0
            end = self._map(symbol).get(target) or {}
            rows.append({
                "symbol": symbol,
                "price": _finite(end.get("close")),
                "returns_pct": coin_returns,
                "relative_pp": relative,
                "relative_delta_pp": delta,
                "rank": ranks[symbol],
                "rank_change": rank_change,
                "quote_volume": _finite(end.get("quote_volume")),
                "volume_multiple": self._volume_multiple(symbol, target),
                "beta_1h": beta,
                "beta_adjusted_1h_pp": beta_adjusted,
                "fixed_anchor_relative_pp": fixed_relative,
                "extension": self._extension(symbol, target),
                "description": self._label(
                    coin_returns.get("15m"),
                    btc_returns.get("15m"),
                    relative.get("15m"),
                ),
                "quality": self._quality(symbol, target, now),
            })
        valid_15m = sum(
            1 for row in rows if row["relative_pp"].get("15m") is not None
        )
        long_candidates = [
            row for row in rows
            if row["quality"]["status"] != "MISSING"
            and row["relative_pp"].get("15m") is not None
            and row["relative_pp"].get("1h") is not None
            and float(row["relative_pp"]["15m"]) > 0
            and float(row["relative_pp"]["1h"]) > 0
            and row["extension"] != "EXTENDED_UP"
        ]
        short_candidates = [
            row for row in rows
            if row["quality"]["status"] != "MISSING"
            and row["relative_pp"].get("15m") is not None
            and row["relative_pp"].get("1h") is not None
            and float(row["relative_pp"]["15m"]) < 0
            and float(row["relative_pp"]["1h"]) < 0
            and row["extension"] != "EXTENDED_DOWN"
        ]
        long_candidates.sort(
            key=lambda row: (
                -float(row["relative_pp"]["15m"]),
                -float(row["relative_pp"]["1h"]),
                row["symbol"],
            )
        )
        short_candidates.sort(
            key=lambda row: (
                float(row["relative_pp"]["15m"]),
                float(row["relative_pp"]["1h"]),
                row["symbol"],
            )
        )
        long_rank = {row["symbol"]: idx for idx, row in enumerate(long_candidates, start=1)}
        short_rank = {row["symbol"]: idx for idx, row in enumerate(short_candidates, start=1)}
        live_selection = str(
            os.environ.get("V5_RS_MATRIX_LIVE_SELECTION", "0") or "0"
        ).lower() in {"1", "true", "yes", "on"}
        for row in rows:
            symbol = str(row["symbol"])
            row["selection"] = {
                "long_priority_rank": long_rank.get(symbol),
                "short_priority_rank": short_rank.get(symbol),
                "long_eligible": symbol in long_rank,
                "short_eligible": symbol in short_rank,
                "research_only": not live_selection,
                "creates_open_permission": False,
            }
        btc_row = self._map(self.benchmark).get(target) or {}
        return {
            "schema": SCHEMA,
            "research_only": not live_selection,
            "grants_entry_permission": False,
            "opens_affected": live_selection,
            "generated_at_ms": now,
            "minute_ms": target,
            "benchmark": self.benchmark,
            "trade_symbol_count": len(self.trade_symbols),
            "trade_symbols": list(self.trade_symbols),
            "valid_count_15m": valid_15m,
            "anchor_ms": int(anchor_ms) if anchor_ms else None,
            "btc": {
                "symbol": self.benchmark,
                "price": _finite(btc_row.get("close")),
                "returns_pct": btc_returns,
                "quality": self._quality(self.benchmark, target, now),
            },
            "rows": rows,
        }


def _read_anchor(state_dir: Path) -> int | None:
    path = state_dir / "relative_btc_anchor.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        value = int(raw.get("anchor_ms", 0) or 0)
        return value if value > 0 else None
    except Exception:
        return None


def write_frame(state_dir: Path | str, frame: dict[str, Any]) -> None:
    root = Path(state_dir)
    root.mkdir(parents=True, exist_ok=True)
    latest = root / "relative_btc_matrix_1m_latest.json"
    tmp = latest.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(frame, ensure_ascii=False), encoding="utf-8")
    tmp.replace(latest)
    minute_ms = int(frame.get("minute_ms", 0) or 0)
    day = datetime.fromtimestamp(minute_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
    history = root / "relative_btc_matrix_1m" / f"{day}.jsonl"
    history.parent.mkdir(parents=True, exist_ok=True)
    with history.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(frame, ensure_ascii=False) + "\n")


async def _fetch_rows_with_retry(
    *,
    fetcher: Callable[..., list[dict[str, Any]]],
    symbol: str,
    limit: int,
    testnet: bool,
    sem: asyncio.Semaphore,
) -> list[dict[str, Any]]:
    """Retry startup backfills without making the normal minute tail noisy."""
    attempts = 3 if int(limit) >= 241 else 1
    for attempt in range(attempts):
        if attempt:
            # Release the shared slot between attempts and stagger symbols so a
            # transient Binance throttle does not keep failing the same cohort.
            jitter = (sum(ord(ch) for ch in symbol) % 7) * 0.05
            await asyncio.sleep(0.25 * attempt + jitter)
        try:
            async with sem:
                rows = await asyncio.wait_for(
                    asyncio.to_thread(
                        fetcher,
                        symbol,
                        interval="1m",
                        limit=int(limit),
                        timeout_s=8.0,
                        testnet=bool(testnet),
                    ),
                    timeout=12.0,
                )
            if rows:
                return list(rows)
        except Exception:
            continue
    return []


async def run_research_loop(
    *,
    state_dir: Path | str,
    fetcher: Callable[..., list[dict[str, Any]]],
    testnet: bool = False,
) -> None:
    """Fetch one synchronized public 1m matrix per minute."""
    enabled = str(os.environ.get("V5_RS_MATRIX_1M_ENABLE", "1") or "1").lower()
    if enabled not in {"1", "true", "yes", "on"}:
        while True:
            await asyncio.sleep(3600.0)
    matrix = RelativeBtcMatrix()
    sem = asyncio.Semaphore(max(1, min(8, int(os.environ.get("V5_RS_MATRIX_CONCURRENCY", "4") or 4))))
    boot = True
    last_target = 0
    while True:
        try:
            now_ms = int(time.time() * 1000)
            target = (now_ms // BAR_MS - 1) * BAR_MS
            if target <= last_target:
                await asyncio.sleep(min(5.0, max(1.0, (target + 2 * BAR_MS - now_ms) / 1000.0)))
                continue
            async def _fetch(symbol: str) -> tuple[str, list[dict[str, Any]]]:
                limit = matrix.fetch_limit(symbol, boot=boot)
                rows = await _fetch_rows_with_retry(
                    fetcher=fetcher,
                    symbol=symbol,
                    limit=limit,
                    testnet=bool(testnet),
                    sem=sem,
                )
                return symbol, rows

            fetched = await asyncio.gather(*[_fetch(symbol) for symbol in matrix.symbols])
            for symbol, rows in fetched:
                matrix.ingest(symbol, rows)
            frame = matrix.build_frame(
                target_ms=target,
                now_ms=int(time.time() * 1000),
                anchor_ms=_read_anchor(Path(state_dir)),
            )
            write_frame(state_dir, frame)
            last_target = target
            boot = False
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("relative_btc matrix minute failed; retrying")
            await asyncio.sleep(5.0)

