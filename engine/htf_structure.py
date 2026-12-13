"""Higher-timeframe structure for TREND detection (4H / 1D / 72h).

3m |EMA50-EMA200|/ATR is NOT a large-trend detector. STRONG_* requires
4H HH/HL or 4H EMA slope PLUS same-direction 72h return. ADX is a veto.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import Any


TF_4H_MS = 4 * 3600 * 1000
TF_1D_MS = 24 * 3600 * 1000
BARS_3M_72H = 1440
BARS_3M_48H = 960
BARS_3M_24H = 480
BARS_3M_8H = 160
BARS_3M_4H = 80


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError):
        return float(default)


def _safe(v: float, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if math.isnan(x) or math.isinf(x):
        return default
    return x


@dataclass
class HtfSnapshot:
    ret_72h: float = 0.0
    ret_48h: float = 0.0
    ret_24h: float = 0.0
    ret_8h: float = 0.0
    ret_4h: float = 0.0
    ready: bool = False
    ready_72h: bool = False
    ema20_4h: float = 0.0
    ema50_4h: float = 0.0
    ema200_4h: float = 0.0
    atr_4h: float = 0.0
    ema_slope_4h: float = 0.0
    structure: str = ""  # HHHL / LHLL / MIXED
    direction: str = "NEUTRAL"
    last_4h_high: float = 0.0
    last_4h_low: float = 0.0
    last_4h_close: float = 0.0
    n_4h: int = 0
    ema200_ready: bool = False
    native_4h_seeded: int = 0
    n_3m: int = 0
    last_3m_ts: int = 0
    max_gap_bars_4h: int = 0
    contiguous_4h: bool = True
    window_4h_ok: bool = False
    window_8h_ok: bool = False
    expected_3m_4h: int = 0
    actual_3m_4h: int = 0
    expected_3m_8h: int = 0
    actual_3m_8h: int = 0
    gap_count_4h: int = 0
    gap_count_8h: int = 0
    window_start_4h: int = 0
    window_end_4h: int = 0
    latest_completed_ts: int = 0



def near_window_contiguous(
    closes: list[tuple[int, float]],
    n_bars: int = BARS_3M_4H,
    bar_ms: int = 180_000,
    max_gap_bars: int = 2,
) -> tuple[bool, int, int]:
    """Return (contiguous, last_ts_ms, max_gap_bars) for last n_bars closes."""
    last_ts = int(closes[-1][0] or 0) if closes else 0
    if len(closes) < n_bars:
        # Too short to prove a hole; coverage uses vote count separately.
        return True, last_ts, 0
    chunk = closes[-n_bars:]
    max_gap = 1
    stamped = 0
    for i in range(1, len(chunk)):
        t0 = int(chunk[i - 1][0] or 0)
        t1 = int(chunk[i][0] or 0)
        if t0 <= 0 or t1 <= 0:
            continue
        stamped += 1
        gap = max(1, int((t1 - t0) // bar_ms))
        if gap > max_gap:
            max_gap = gap
    if stamped <= 0:
        return True, last_ts, 0
    return max_gap <= max_gap_bars, last_ts, max_gap


class HtfStructureTracker:
    """Resample 3m bars into completed 4H/1D bars. No lookahead on forming bar."""

    def __init__(self) -> None:
        self._closes: list[tuple[int, float]] = []
        self._n_3m = 0
        self._cur_4h_key: int | None = None
        self._cur_4h: list[float] | None = None  # o,h,l,c
        self._cur_4h_opens: list[int] = []
        self._bars_4h: list[tuple[float, float, float, float]] = []
        self._ema20 = 0.0
        self._ema50 = 0.0
        self._ema200 = 0.0
        self._ema20_prev = 0.0
        self._atr_4h = 0.0
        self._prev_4h_c = 0.0
        self._n_4h = 0
        self._native_4h_seeded = 0
        self._latest_seeded_4h_key: int | None = None

    def on_bar(
        self,
        *,
        timestamp: Any = 0,
        open_: float = 0.0,
        high: float = 0.0,
        low: float = 0.0,
        close: float = 0.0,
        volume: float = 0.0,
    ) -> HtfSnapshot:
        _ = volume
        ts = int(_safe(timestamp, 0.0))
        o = _safe(open_)
        h = _safe(high)
        lo = _safe(low)
        c = _safe(close)
        if c <= 0:
            return self.snapshot()
        if o <= 0:
            o = c
        if h <= 0:
            h = max(o, c)
        if lo <= 0:
            lo = min(o, c)
        self._n_3m += 1
        self._closes.append((ts, c))
        if len(self._closes) > BARS_3M_72H + 8:
            self._closes = self._closes[-(BARS_3M_72H + 8):]

        if ts > 0:
            key = ts // TF_4H_MS
        else:
            key = self._n_3m // 80

        if self._cur_4h_key is None:
            self._cur_4h_key = key
            self._cur_4h = [o, h, lo, c]
            self._cur_4h_opens = [ts] if ts > 0 else []
        elif key != self._cur_4h_key:
            already_seeded = (
                self._latest_seeded_4h_key is not None
                and int(self._cur_4h_key) <= int(self._latest_seeded_4h_key)
            )
            if (not already_seeded) and self._bucket_4h_valid(
                self._cur_4h_key, self._cur_4h_opens
            ):
                self._finalize_4h(self._cur_4h)
            self._cur_4h_key = key
            self._cur_4h = [o, h, lo, c]
            self._cur_4h_opens = [ts] if ts > 0 else []
        else:
            b = self._cur_4h
            assert b is not None
            b[1] = max(b[1], h)
            b[2] = min(b[2], lo)
            b[3] = c
            if ts > 0:
                self._cur_4h_opens.append(ts)
        return self.snapshot()

    def reset(self) -> None:
        self.__init__()

    def rebuild_from_klines(self, klines: list) -> None:
        self.reset()
        for k in klines or []:
            self.on_bar(
                timestamp=(k or {}).get("timestamp", 0),
                open_=(k or {}).get("open", 0.0),
                high=(k or {}).get("high", 0.0),
                low=(k or {}).get("low", 0.0),
                close=(k or {}).get("close", 0.0),
                volume=(k or {}).get("volume", 0.0),
            )

    def seed_from_native_4h(
        self,
        klines: list,
        *,
        completed_through_ms: int = 0,
    ) -> int:
        """Seed long-horizon indicators from completed exchange 4H candles.

        This must run before overlapping 3m warmup. Seeded bucket keys are
        remembered so the later 3m replay cannot count the same 4H candle twice.
        """
        if self._n_3m or self._n_4h:
            raise RuntimeError("native_4h_seed_requires_fresh_tracker")
        rows: list[tuple[int, list[float]]] = []
        for raw in klines or []:
            k = raw or {}
            try:
                ts = int(k.get("timestamp", k.get("t", 0)) or 0)
                o = _safe(k.get("open", k.get("o", 0.0)))
                h = _safe(k.get("high", k.get("h", 0.0)))
                lo = _safe(k.get("low", k.get("l", 0.0)))
                c = _safe(k.get("close", k.get("c", 0.0)))
            except (AttributeError, TypeError, ValueError):
                continue
            if ts <= 0 or min(o, h, lo, c) <= 0:
                continue
            # REST normally includes the currently forming candle.
            if completed_through_ms > 0 and ts + TF_4H_MS > int(completed_through_ms):
                continue
            rows.append((ts, [o, h, lo, c]))
        for ts, bar in sorted(rows, key=lambda item: item[0]):
            self._finalize_4h(bar)
            self._latest_seeded_4h_key = ts // TF_4H_MS
        self._native_4h_seeded = len(rows)
        return self._native_4h_seeded

    def _bucket_4h_valid(self, key: int | None, opens: list[int]) -> bool:
        """A synthesized 4h bar is invalid if any 3m hole exists in its interval."""
        if key is None:
            return False
        have_list = sorted(int(t) for t in opens if int(t or 0) > 0)
        have = set(have_list)
        if not have_list:
            return False
        aligned = all(t % 180_000 == 0 for t in have_list)
        if aligned:
            start = int(key) * TF_4H_MS
            expected = [start + i * 180_000 for i in range(80)]
            return all(o in have for o in expected)
        for i in range(1, len(have_list)):
            if have_list[i] - have_list[i - 1] > 180_000:
                return False
        return len(have_list) >= 2

    def _finalize_4h(self, bar: list[float] | None) -> None:
        if not bar:
            return
        o, h, lo, c = bar
        if self._prev_4h_c > 0:
            tr = max(h - lo, abs(h - self._prev_4h_c), abs(lo - self._prev_4h_c))
        else:
            tr = max(h - lo, 0.0)
        self._n_4h += 1
        if self._n_4h == 1:
            self._ema20 = c
            self._ema50 = c
            self._ema200 = c
            self._atr_4h = tr
        else:
            self._ema20_prev = self._ema20
            a20 = 2.0 / 21.0
            a50 = 2.0 / 51.0
            a200 = 2.0 / 201.0
            self._ema20 = a20 * c + (1.0 - a20) * self._ema20
            self._ema50 = a50 * c + (1.0 - a50) * self._ema50
            self._ema200 = a200 * c + (1.0 - a200) * self._ema200
            self._atr_4h = (self._atr_4h * 13.0 + tr) / 14.0 if self._atr_4h > 0 else tr
        self._prev_4h_c = c
        self._bars_4h.append((o, h, lo, c))
        if len(self._bars_4h) > 16:
            self._bars_4h = self._bars_4h[-16:]

    def snapshot(self) -> HtfSnapshot:
        ret_72h = 0.0
        ret_48h = 0.0
        ret_24h = 0.0
        ret_8h = 0.0
        ret_4h = 0.0
        ready_72h = False
        n = len(self._closes)
        p1 = self._closes[-1][1] if n else 0.0
        if n >= BARS_3M_72H + 1:
            p0 = self._closes[-(BARS_3M_72H + 1)][1]
            if p0 > 0 and p1 > 0:
                ret_72h = p1 / p0 - 1.0
                ready_72h = True
        if n >= BARS_3M_48H + 1:
            p0 = self._closes[-(BARS_3M_48H + 1)][1]
            if p0 > 0 and p1 > 0:
                ret_48h = p1 / p0 - 1.0
        if n >= BARS_3M_24H + 1:
            p0 = self._closes[-(BARS_3M_24H + 1)][1]
            if p0 > 0 and p1 > 0:
                ret_24h = p1 / p0 - 1.0
        from engine.orthogonal.coverage import WIN_4H_MS, WIN_8H_MS, window_return
        r4, rep4 = window_return(self._closes, window_ms=WIN_4H_MS)
        r8, rep8 = window_return(self._closes, window_ms=WIN_8H_MS)
        if r4 is not None:
            ret_4h = r4
        if r8 is not None:
            ret_8h = r8
        structure = ""
        if len(self._bars_4h) >= 3:
            _o1, h1, l1, _c1 = self._bars_4h[-3]
            _o2, h2, l2, _c2 = self._bars_4h[-2]
            hh = h2 > h1
            hl = l2 > l1
            lh = h2 < h1
            ll = l2 < l1
            if hh and hl:
                structure = "HHHL"
            elif lh and ll:
                structure = "LHLL"
            else:
                structure = "MIXED"
                if len(self._bars_4h) >= 4:
                    _o0, h0, l0, _c0 = self._bars_4h[-4]
                    if h2 > h0 and l2 > l0:
                        structure = "HHHL"
                    elif h2 < h0 and l2 < l0:
                        structure = "LHLL"
        slope = 0.0
        if self._ema20 > 0 and self._ema20_prev > 0:
            slope = self._ema20 - self._ema20_prev
        elif self._ema50 > 0 and self._ema200 > 0:
            slope = self._ema50 - self._ema200
        direction = "NEUTRAL"
        ema_up = self._ema50 > 0 and self._ema200 > 0 and self._ema50 > self._ema200
        ema_dn = self._ema50 > 0 and self._ema200 > 0 and self._ema50 < self._ema200
        if structure == "HHHL" or (ema_up and slope >= 0):
            direction = "BULLISH"
        if structure == "LHLL" or (ema_dn and slope <= 0):
            if direction == "BULLISH":
                direction = "NEUTRAL"
            else:
                direction = "BEARISH"
        last_h = last_l = last_c = 0.0
        if self._bars_4h:
            _o, last_h, last_l, last_c = self._bars_4h[-1]
        ema200_ready = bool(self._n_4h >= 200)
        ready = bool(ready_72h and ema200_ready)
        contig, last_ts, max_gap = near_window_contiguous(self._closes)
        contig = bool(contig and getattr(rep4, "ok", False))
        return HtfSnapshot(
            ret_72h=round(ret_72h, 6),
            ret_48h=round(ret_48h, 6),
            ret_24h=round(ret_24h, 6),
            ret_8h=round(ret_8h, 6),
            ret_4h=round(ret_4h, 6),
            ready=ready,
            ready_72h=ready_72h,
            ema20_4h=round(self._ema20, 8),
            ema50_4h=round(self._ema50, 8),
            ema200_4h=round(self._ema200, 8),
            atr_4h=round(self._atr_4h, 8),
            ema_slope_4h=round(slope, 8),
            structure=structure,
            direction=direction,
            last_4h_high=last_h,
            last_4h_low=last_l,
            last_4h_close=last_c,
            n_4h=self._n_4h,
            ema200_ready=ema200_ready,
            native_4h_seeded=self._native_4h_seeded,
            n_3m=self._n_3m,
            last_3m_ts=int(last_ts or 0),
            max_gap_bars_4h=int(max(max_gap or 0, getattr(rep4, "largest_gap", 0) or 0)),
            contiguous_4h=bool(contig),
            window_4h_ok=bool(getattr(rep4, "ok", False)),
            window_8h_ok=bool(getattr(rep8, "ok", False)),
            expected_3m_4h=int(getattr(rep4, "expected_bars", 0) or 0),
            actual_3m_4h=int(getattr(rep4, "actual_bars", 0) or 0),
            expected_3m_8h=int(getattr(rep8, "expected_bars", 0) or 0),
            actual_3m_8h=int(getattr(rep8, "actual_bars", 0) or 0),
            gap_count_4h=int(getattr(rep4, "gap_count", 0) or 0),
            gap_count_8h=int(getattr(rep8, "gap_count", 0) or 0),
            window_start_4h=int(getattr(rep4, "window_start", 0) or 0),
            window_end_4h=int(getattr(rep4, "window_end", 0) or 0),
            latest_completed_ts=int(getattr(rep4, "latest_completed_ts", 0) or last_ts or 0),
        )


def htf_ret_threshold() -> float:
    return max(0.0, _env_float("V5_REGIME_HTF_RET", 0.04))


def adx_strong_min() -> float:
    return max(0.0, _env_float("V5_REGIME_ADX_STRONG_MIN", 18.0))


def adx_range_max() -> float:
    return max(0.0, _env_float("V5_REGIME_ADX_RANGE_MAX", 30.0))
