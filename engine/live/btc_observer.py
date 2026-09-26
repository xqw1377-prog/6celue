"""BTC market observer — updates 4H/1D bias even when BTC is not traded.

Live trade lists often exclude BTCUSDT. Router still needs a real btc_bias
from BTC klines (not FLAT-when-absent). This module never places orders.
"""
from __future__ import annotations

import logging
import threading
from collections import deque
from typing import Any

from engine.alpha_override import BTCDirectionManager
from engine.htf_structure import HtfStructureTracker, HtfSnapshot

logger = logging.getLogger("btc_observer")

_LOCK = threading.Lock()
_HTF = HtfStructureTracker()
# BTC 3m closed-bar close series — 独立参考源（RegimeOverlay 等只读，不参与广度投票）
_BTC_CLOSES: "deque[tuple[int, float]]" = deque(maxlen=2000)
_BTC_OHLCV: "deque[tuple[int, float, float, float, float, float]]" = deque(maxlen=600)


def record_close(ts_ms: int, close: float) -> None:
    """Record one closed BTC 3m close (dedup + drop out-of-order)."""
    try:
        ts_i = int(ts_ms or 0)
        c = float(close or 0.0)
        if ts_i <= 0 or c <= 0:
            return
        with _LOCK:
            if _BTC_CLOSES and ts_i <= _BTC_CLOSES[-1][0]:
                return
            _BTC_CLOSES.append((ts_i, c))
    except Exception:
        pass


def record_ohlcv(
    ts_ms: int,
    open_: float,
    high: float,
    low: float,
    close: float,
    volume: float = 0.0,
) -> None:
    try:
        ts_i = int(ts_ms or 0)
        o = float(open_ or 0.0)
        h = float(high or 0.0)
        lo = float(low or 0.0)
        c = float(close or 0.0)
        v = float(volume or 0.0)
        if ts_i <= 0 or c <= 0:
            return
        with _LOCK:
            if _BTC_OHLCV and ts_i <= _BTC_OHLCV[-1][0]:
                return
            _BTC_OHLCV.append((ts_i, o, h, lo, c, v))
    except Exception:
        pass


def recent_closes(n: int = 1200) -> list[float]:
    """Last n BTC closed 3m closes (oldest → newest)."""
    with _LOCK:
        k = max(0, int(n))
        if k >= len(_BTC_CLOSES):
            return [c for _, c in _BTC_CLOSES]
        return [c for _, c in list(_BTC_CLOSES)[-k:]]


def recent_ohlcv(n: int = 500) -> list[tuple[int, float, float, float, float, float]]:
    with _LOCK:
        k = max(0, int(n))
        rows = list(_BTC_OHLCV)
        return rows[-k:] if k < len(rows) else list(rows)


def last_close_ts_ms() -> int:
    with _LOCK:
        return int(_BTC_CLOSES[-1][0]) if _BTC_CLOSES else 0


def htf_tracker() -> HtfStructureTracker:
    return _HTF


def reset() -> None:
    global _HTF
    with _LOCK:
        _HTF = HtfStructureTracker()
        _BTC_CLOSES.clear()
        _BTC_OHLCV.clear()


def snapshot() -> HtfSnapshot:
    with _LOCK:
        return _HTF.snapshot()


def _bias_from_snap(snap: HtfSnapshot, price: float = 0.0) -> str:
    if not snap.ready_72h:
        return "FLAT"
    if snap.direction == "BULLISH" and snap.ret_72h > 0:
        return "BULLISH"
    if snap.direction == "BEARISH" and snap.ret_72h < 0:
        return "BEARISH"
    px = float(price or snap.last_4h_close or 0.0)
    if px > 0 and snap.ema200_4h > 0:
        dist = (px - snap.ema200_4h) / snap.ema200_4h
        if dist > 0.005 and snap.ret_72h > 0:
            return "BULLISH"
        if dist < -0.005 and snap.ret_72h < 0:
            return "BEARISH"
    return "FLAT"


def feed_ohlcv(
    *,
    timestamp: Any = 0,
    open_: float = 0.0,
    high: float = 0.0,
    low: float = 0.0,
    close: float = 0.0,
    volume: float = 0.0,
    omega: float = 0.0,
    vol_ratio: float = 0.0,
    ema50_3m: float = 0.0,
    ema200_3m: float = 0.0,
    h_max_4h: float = 0.0,
    l_min_4h: float = 0.0,
) -> str:
    """Push one BTC 3m bar. Updates HTF + BTCDirectionManager. Returns bias."""
    with _LOCK:
        snap = _HTF.on_bar(
            timestamp=timestamp,
            open_=open_,
            high=high,
            low=low,
            close=close,
            volume=volume,
        )
    try:
        ts_i0 = int(timestamp or 0)
    except (TypeError, ValueError):
        ts_i0 = 0
    record_close(ts_i0, float(close or 0.0))
    record_ohlcv(ts_i0, float(open_ or 0.0), float(high or 0.0), float(low or 0.0), float(close or 0.0), float(volume or 0.0))
    try:
        ts = float(int(timestamp or 0))
        if ts > 1e12:
            ts = ts / 1000.0
    except (TypeError, ValueError):
        ts = 0.0
    try:
        BTCDirectionManager.update(
            omega=float(omega or 0.0),
            vol_ratio=float(vol_ratio or 0.0),
            price=float(close or 0.0),
            turnover_3m=0.0,
            h_max_4h=float(h_max_4h or 0.0),
            l_min_4h=float(l_min_4h or 0.0),
            ema_200=float(ema200_3m or 0.0),
            ema_50=float(ema50_3m or 0.0),
            timestamp=ts,
        )
        BTCDirectionManager.update_htf(
            ema50_4h=snap.ema50_4h,
            ema200_4h=snap.ema200_4h,
            ret_72h=snap.ret_72h,
            structure=snap.structure,
            ready=snap.ready,
        )
    except Exception as exc:
        logger.debug("btc_observer manager update failed: %s", exc)
    try:
        ts_i = int(timestamp or 0)
    except (TypeError, ValueError):
        ts_i = 0
    o = float(open_ or 0.0)
    h = float(high or 0.0)
    lo = float(low or 0.0)
    c = float(close or 0.0)
    v = float(volume or 0.0)
    try:
        from engine.orthogonal.btc_quality import get_btc_quality
        get_btc_quality().on_completed_3m(
            ts_ms=ts_i,
            open_=o,
            high=h,
            low=lo,
            close=c,
            now_ms=(ts_i + 180_000) if ts_i else 0,
        )
    except Exception as exc:
        logger.debug("btc_observer quality update failed: %s", exc)
    try:
        from datetime import datetime, timedelta, timezone
        from engine.btc_shock_reversal import BtcShockReversalManager
        ts_s = float(ts or 0.0)
        if ts_s > 1e12:
            ts_s = ts_s / 1000.0
        hour_cn = 0
        if ts_s > 0:
            hour_cn = int(datetime.fromtimestamp(ts_s, tz=timezone(timedelta(hours=8))).hour)
        mgr = BtcShockReversalManager.get()
        mgr.feed_btc_bar_volume(ts=ts_s, volume=v, hour_cn=hour_cn)
        if c > 0 and ts_s > 0:
            mgr.feed_quote("BTCUSDT", ts_s, c)
        from engine.btc_reversal import BtcReversalManager
        BtcReversalManager.get().feed_btc_bar(ts_s, o, h, lo, c, v)
    except Exception as exc:
        logger.debug("btc_observer shock-reversal volume feed failed: %s", exc)
    try:
        from engine.orthogonal.runtime import get_runtime
        from engine.orthogonal.constants import p2_enabled
        rt = get_runtime()
        rt.shock.on_btc_3m(
            ts_ms=ts_i,
            open_=o,
            high=h,
            low=lo,
            close=c,
            volume=v,
            index_close=c,
        )
        if p2_enabled() and o > 0 and c > 0:
            rt.beta.on_btc_ret(c / o - 1.0, ts_i)
        try:
            rt.btc_ret_4h = float(getattr(snap, "ret_4h", 0.0) or 0.0)
            rt.btc_ret_8h = float(getattr(snap, "ret_8h", 0.0) or 0.0)
            if "BTCUSDT" not in (getattr(rt, "ticker_24h_pct", None) or {}):
                rt.btc_ret_24h = float(getattr(snap, "ret_24h", 0.0) or 0.0)
            xs = recent_closes(400)
            if len(xs) >= 361 and xs[-361] > 0 and xs[-1] > 0:
                rt.btc_ret_18h = xs[-1] / xs[-361] - 1.0
        except Exception:
            pass
        try:
            import time as _time
            now_ms = int(_time.time() * 1000)
            if ts_i > 0 and 0 <= (now_ms - ts_i) < 20 * 60 * 1000:
                from engine.orthogonal.directional_guard import tick_from_runtime
                tick_from_runtime(rt, bar_ts_ms=ts_i)
        except Exception as exc:
            logger.debug("btc_observer p0 tick failed: %s", exc)
    except Exception as exc:
        logger.debug("btc_observer runtime shock feed failed: %s", exc)
    return _bias_from_snap(snap, float(close or 0.0))


def feed_from_trader(trader: Any, bar: Any) -> str:
    return feed_ohlcv(
        timestamp=getattr(bar, "timestamp", 0),
        open_=float(getattr(bar, "open", 0.0) or 0.0),
        high=float(getattr(bar, "high", 0.0) or 0.0),
        low=float(getattr(bar, "low", 0.0) or 0.0),
        close=float(getattr(bar, "close", 0.0) or 0.0),
        volume=float(getattr(bar, "volume", 0.0) or 0.0),
        omega=float(getattr(trader, "_cur_omega", 0.0) or 0.0),
        vol_ratio=float(getattr(trader, "_cur_vol_ratio", 0.0) or 0.0),
        ema50_3m=float(getattr(trader, "_ema_50", 0.0) or 0.0),
        ema200_3m=float(getattr(trader, "_ema_200", 0.0) or 0.0),
        h_max_4h=float(getattr(trader, "_cur_h_max_4h", 0.0) or 0.0),
        l_min_4h=float(getattr(trader, "_cur_l_min_4h", 0.0) or 0.0),
    )


def feed_kline(kline: dict[str, Any]) -> str:
    return feed_ohlcv(
        timestamp=kline.get("timestamp") or kline.get("t") or 0,
        open_=float(kline.get("open") or kline.get("o") or 0.0),
        high=float(kline.get("high") or kline.get("h") or 0.0),
        low=float(kline.get("low") or kline.get("l") or 0.0),
        close=float(kline.get("close") or kline.get("c") or 0.0),
        volume=float(kline.get("volume") or kline.get("v") or 0.0),
    )


def current_bias() -> str:
    try:
        htf = BTCDirectionManager.get_htf_bias()
        if htf in {"BULLISH", "BEARISH", "LONG", "SHORT"}:
            return htf
    except Exception:
        pass
    snap = snapshot()
    return _bias_from_snap(snap)


async def on_kline(symbol: str, kline: dict[str, Any]) -> None:
    """WS/REST callback signature matching V5TradingAgent.on_kline."""
    _ = symbol
    if not isinstance(kline, dict):
        return
    closed = kline.get("is_closed", kline.get("x", True))
    if closed is False:
        return
    feed_kline(kline)
