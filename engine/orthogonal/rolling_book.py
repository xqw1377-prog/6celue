"""Same-as_of rolling tick book for MajorTrendDetector.

Price returns come from lastPrice ticks. Quote volume comes from
closed kline quote_volume sums — never from 24h ticker quoteVolume
deltas (those mix new prints with the print rolling out of the 24h
window).
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Any, Iterable

from engine.orthogonal.constants import env_float, env_int, is_btc_symbol


@dataclass(frozen=True)
class Tick:
    ts_ms: int
    price: float
    quote_cum: float = 0.0
    taker_buy_quote_cum: float = 0.0


@dataclass(frozen=True)
class BarQuote:
    close_ms: int
    quote: float
    taker_buy_quote: float = -1.0


@dataclass(frozen=True)
class SymbolWindow:
    symbol: str
    ready: bool
    ret: float = 0.0
    vol_60: float = 0.0
    vol_180: float = 0.0
    taker_buy_60: float = 0.0
    taker_buy_180: float = 0.0
    price_now: float = 0.0
    price_then: float = 0.0
    age_s: float = 0.0
    lag_s: float = 0.0
    vol_known: bool = True
    taker_known: bool = False
    vol_source: str = ""


def max_tick_lag_s() -> float:
    return max(1.0, env_float("V5_MAJOR_TREND_MAX_LAG_S", 20.0))


class SymbolSeries:
    def __init__(self, *, maxlen: int = 900) -> None:
        cap = max(32, int(maxlen))
        self.ticks: deque[Tick] = deque(maxlen=cap)
        self.bars: deque[BarQuote] = deque(maxlen=cap)

    def push(self, tick: Tick) -> None:
        if tick.ts_ms <= 0 or tick.price <= 0:
            return
        if self.ticks and self.ticks[-1].ts_ms == tick.ts_ms:
            self.ticks[-1] = tick
            return
        if self.ticks and tick.ts_ms < self.ticks[-1].ts_ms:
            return
        self.ticks.append(tick)

    def push_bar(self, bar: BarQuote) -> None:
        if bar.close_ms <= 0 or bar.quote < 0:
            return
        if self.bars and self.bars[-1].close_ms == bar.close_ms:
            self.bars[-1] = bar
            return
        if self.bars and bar.close_ms < self.bars[-1].close_ms:
            return
        self.bars.append(bar)

    def latest(self, as_of_ms: int | None = None) -> Tick | None:
        if not self.ticks:
            return None
        if as_of_ms is None:
            return self.ticks[-1]
        found: Tick | None = None
        for t in self.ticks:
            if t.ts_ms <= as_of_ms:
                found = t
            else:
                break
        return found

    def at_or_before(self, ts_ms: int) -> Tick | None:
        return self.latest(ts_ms)

    def oldest(self) -> Tick | None:
        return self.ticks[0] if self.ticks else None

    def quote_in_window(self, *, as_of_ms: int, window_s: float) -> tuple[float, bool, float, bool]:
        span_ms = int(max(1.0, float(window_s)) * 1000.0)
        bars = list(self.bars)
        if len(bars) >= 2:
            gaps = [
                int(b.close_ms) - int(a.close_ms)
                for a, b in zip(bars, bars[1:])
                if int(b.close_ms) > int(a.close_ms)
            ]
            min_gap = min(gaps) if gaps else 0
            # 3m klines cannot reconstruct a 60s window.
            if min_gap >= int(span_ms * 1.5):
                return 0.0, False, 0.0, False
        elif len(bars) == 1 and float(window_s) < 150:
            return 0.0, False, 0.0, False
        start = int(as_of_ms) - span_ms
        vol = 0.0
        taker = 0.0
        n = 0
        taker_n = 0
        for b in bars:
            if start < int(b.close_ms) <= int(as_of_ms):
                vol += float(b.quote or 0.0)
                n += 1
                if float(b.taker_buy_quote) >= 0:
                    taker += float(b.taker_buy_quote)
                    taker_n += 1
        known = n > 0
        taker_known = known and taker_n == n
        return float(vol), known, float(taker), taker_known

    def window(self, *, as_of_ms: int, window_s: float) -> SymbolWindow:
        sym = ""
        now = self.latest(as_of_ms)
        if now is None:
            return SymbolWindow(symbol=sym, ready=False, vol_known=False, taker_known=False)
        span_ms = int(max(1.0, float(window_s)) * 1000.0)
        then = self.at_or_before(as_of_ms - span_ms)
        oldest = self.oldest()
        age_s = (now.ts_ms - oldest.ts_ms) / 1000.0 if oldest is not None else 0.0
        lag_s = max(0.0, (int(as_of_ms) - int(now.ts_ms)) / 1000.0)
        span_ok = then is not None and then.price > 0 and now.price > 0 and age_s + 1e-9 >= float(window_s)
        fresh = lag_s <= max_tick_lag_s() + 1e-9
        ready = bool(span_ok and fresh)
        ret = 0.0
        if ready and then is not None and then.price > 0:
            ret = now.price / then.price - 1.0
        vol, vol_known, taker, taker_known = self.quote_in_window(as_of_ms=as_of_ms, window_s=window_s)
        longish = float(window_s) >= 150
        return SymbolWindow(
            symbol=sym,
            ready=bool(ready),
            ret=float(ret),
            vol_60=0.0 if longish else float(vol),
            vol_180=float(vol) if longish else 0.0,
            taker_buy_60=0.0,
            taker_buy_180=float(taker) if longish and taker_known else 0.0,
            price_now=float(now.price),
            price_then=float(then.price) if then is not None else 0.0,
            age_s=float(age_s),
            lag_s=float(lag_s),
            vol_known=bool(vol_known),
            taker_known=bool(taker_known) if longish else False,
            vol_source="kline_quote" if vol_known else "unknown",
        )


class RollingBook:
    def __init__(self, *, maxlen: int | None = None) -> None:
        cap = int(maxlen or env_int("V5_MAJOR_TREND_TICK_MAXLEN", 900))
        self._maxlen = max(64, cap)
        self._series: dict[str, SymbolSeries] = {}

    def series(self, symbol: str) -> SymbolSeries:
        s = str(symbol or "").upper()
        m = self._series.get(s)
        if m is None:
            m = SymbolSeries(maxlen=self._maxlen)
            self._series[s] = m
        return m

    def push(
        self,
        symbol: str,
        *,
        ts_ms: int,
        price: float,
        quote_cum: float = 0.0,
        taker_buy_quote_cum: float = 0.0,
    ) -> None:
        self.series(symbol).push(
            Tick(
                ts_ms=int(ts_ms or 0),
                price=float(price or 0.0),
                quote_cum=float(quote_cum or 0.0),
                taker_buy_quote_cum=float(taker_buy_quote_cum or 0.0),
            )
        )

    def push_bar(
        self,
        symbol: str,
        *,
        ts_ms: int,
        quote: float,
        taker_buy_quote: float = -1.0,
    ) -> None:
        self.series(symbol).push_bar(
            BarQuote(
                close_ms=int(ts_ms or 0),
                quote=float(quote),
                taker_buy_quote=float(taker_buy_quote),
            )
        )

    def push_many(self, rows: Iterable[dict[str, Any]], *, ts_ms: int) -> None:
        for row in rows:
            if not isinstance(row, dict):
                continue
            self.push(
                str(row.get("symbol") or ""),
                ts_ms=int(row.get("ts_ms") or ts_ms or 0),
                price=float(row.get("price") or row.get("lastPrice") or 0.0),
            )

    def symbols(self) -> list[str]:
        return sorted(self._series.keys())

    def snapshot(
        self,
        *,
        as_of_ms: int,
        window_s: float = 180.0,
        vol_short_s: float = 60.0,
    ) -> dict[str, SymbolWindow]:
        out: dict[str, SymbolWindow] = {}
        for sym, ser in self._series.items():
            long_w = ser.window(as_of_ms=as_of_ms, window_s=window_s)
            vol60, known60, taker60, taker60_known = ser.quote_in_window(
                as_of_ms=as_of_ms, window_s=vol_short_s
            )
            vol180, known180, taker180, taker180_known = ser.quote_in_window(
                as_of_ms=as_of_ms, window_s=window_s
            )
            out[sym] = SymbolWindow(
                symbol=sym,
                ready=bool(long_w.ready),
                ret=float(long_w.ret),
                vol_60=float(vol60) if known60 else 0.0,
                vol_180=float(vol180) if known180 else 0.0,
                taker_buy_60=float(taker60) if taker60_known else 0.0,
                taker_buy_180=float(taker180) if taker180_known else 0.0,
                price_now=float(long_w.price_now),
                price_then=float(long_w.price_then),
                age_s=float(long_w.age_s),
                lag_s=float(long_w.lag_s),
                vol_known=bool(known180),
                taker_known=bool(taker180_known),
                vol_source=str(long_w.vol_source or ""),
            )
        return out

    def btc_window(self, *, as_of_ms: int, window_s: float = 180.0) -> SymbolWindow | None:
        for sym, win in self.snapshot(as_of_ms=as_of_ms, window_s=window_s).items():
            if is_btc_symbol(sym):
                return win
        return None
