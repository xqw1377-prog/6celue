"""Startup kline freshness: REST-backfill ALL gap ranges, not tail-only.

REST HTTP 200 is not proof the required 3m windows are complete.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import time
from typing import Any

from engine.orthogonal.btc_quality import BAR_3M_MS, bar_event_ts_ms, stale_ms
from exchange.kline_parse import kline_base_volume
from engine.orthogonal.coverage import (
    WIN_8H_MS,
    find_all_gap_ranges,
    latest_completed_ts,
    validate_required_windows,
)

logger = logging.getLogger(__name__)


def kline_open_ts_ms(k: dict[str, Any] | None) -> int:
    try:
        return int((k or {}).get("timestamp") or 0)
    except (TypeError, ValueError):
        return 0


def last_completed_event_ts_ms(klines: list[dict[str, Any]] | None) -> int:
    rows = list(klines or [])
    if not rows:
        return 0
    return bar_event_ts_ms(kline_open_ts_ms(rows[-1]))


def local_klines_need_rest_refresh(
    klines: list[dict[str, Any]] | None,
    *,
    now_ms: int | None = None,
    gate_ms: int | None = None,
) -> bool:
    """True when local tail event time is missing or older than V5_ORTHO_BTC_STALE_MS."""
    ev = last_completed_event_ts_ms(klines)
    if ev <= 0:
        return True
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    gate = int(gate_ms if gate_ms is not None else stale_ms())
    return (now - ev) > gate


def merge_klines_by_ts(
    base: list[dict[str, Any]] | None,
    rest: list[dict[str, Any]] | None,
    *,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    by_ts: dict[int, dict[str, Any]] = {}
    for src in (base or [], rest or []):
        for k in src:
            ts = kline_open_ts_ms(k)
            if ts > 0:
                by_ts[ts] = k
    out = [by_ts[t] for t in sorted(by_ts)]
    if limit is not None and int(limit) > 0:
        out = out[-int(limit):]
    return out


async def _get_klines_range(
    client: Any,
    symbol: str,
    *,
    interval: str,
    limit: int,
    start_ms: int | None = None,
    end_ms: int | None = None,
    timeout_s: float = 12.0,
) -> list[dict[str, Any]]:
    kwargs: dict[str, Any] = {"symbol": symbol, "interval": interval, "limit": int(limit)}
    names: set[str] = {"startTime", "endTime"}
    try:
        names = set(inspect.signature(client.get_klines).parameters)
    except (TypeError, ValueError):
        names = {"startTime", "endTime"}
    if start_ms is not None:
        if "startTime" not in names:
            return []
        kwargs["startTime"] = int(start_ms)
    if end_ms is not None and "endTime" in names:
        kwargs["endTime"] = int(end_ms)
    try:
        rows = await asyncio.wait_for(client.get_klines(**kwargs), timeout=float(timeout_s))
    except TypeError:
        if start_ms is not None or end_ms is not None:
            return []
        rows = await asyncio.wait_for(
            client.get_klines(symbol, interval=interval, limit=int(limit)),
            timeout=float(timeout_s),
        )
    return list(rows or [])


async def rest_page_range(
    client: Any,
    symbol: str,
    *,
    start_open_ms: int,
    end_open_ms: int,
    interval: str = "3m",
    page_limit: int = 1500,
    timeout_s: float = 12.0,
) -> list[dict[str, Any]]:
    """Page REST by start/end. HTTP success with empty/partial pages is allowed."""
    out: list[dict[str, Any]] = []
    cursor = int(start_open_ms)
    end = int(end_open_ms)
    if cursor <= 0 or end < cursor:
        return out
    step = BAR_3M_MS if interval == "3m" else 3_600_000
    safety = 0
    while cursor <= end and safety < 64:
        safety += 1
        batch = await _get_klines_range(
            client,
            symbol,
            interval=interval,
            limit=min(int(page_limit), 1500),
            start_ms=cursor,
            end_ms=end + step - 1,
            timeout_s=timeout_s,
        )
        if not batch:
            break
        out.extend(batch)
        last = kline_open_ts_ms(batch[-1])
        nxt = last + step
        if nxt <= cursor:
            break
        cursor = nxt
        if len(batch) < min(int(page_limit), 1500):
            break
    return merge_klines_by_ts(out, None)


async def rest_fill_all_gaps(
    client: Any,
    symbol: str,
    klines: list[dict[str, Any]],
    *,
    through_event_ts: int | None = None,
    timeout_s: float = 12.0,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], bool, list[tuple[int, int]]]:
    """Scan ALL gap ranges, REST-page each, dedupe+sort. REST 200 != filled.

    Returns (merged, http_attempted, remaining_gaps).
    """
    end_ts = int(through_event_ts) if through_event_ts else latest_completed_ts(klines)
    if end_ts <= 0:
        end_ts = int(time.time() * 1000)
        end_ts = end_ts - (end_ts % BAR_3M_MS)
    from_open = end_ts - WIN_8H_MS - BAR_3M_MS
    # Full-series holes plus required-window tail
    gaps = find_all_gap_ranges(klines, through_event_ts=end_ts, from_open_ts=from_open)
    attempted = False
    merged = list(klines or [])
    for g0, g1 in gaps:
        attempted = True
        try:
            rest = await rest_page_range(
                client, symbol, start_open_ms=g0, end_open_ms=g1, timeout_s=timeout_s,
            )
        except Exception as e:
            logger.warning("[%s] REST gap page failed %s-%s: %s", symbol, g0, g1, e)
            rest = []
        merged = merge_klines_by_ts(merged, rest, limit=limit)
    remain = find_all_gap_ranges(merged, through_event_ts=end_ts, from_open_ts=from_open)
    return merged, attempted, remain


def windows_complete(klines: list[dict[str, Any]] | None, *, end_ts: int | None = None) -> bool:
    ok, _a, _b = validate_required_windows(klines, end_ts=end_ts)
    return bool(ok)


async def rest_refresh_stale_local_klines(
    client: Any,
    symbol: str,
    klines: list[dict[str, Any]],
    trend_klines_1h: list[dict[str, Any]] | None,
    *,
    limit_3m: int,
    limit_1h: int = 0,
    timeout_s: float = 12.0,
    now_ms: int | None = None,
    refresh_1h: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Fill tail AND interior holes. REST success is not window-complete.

    Returns (klines_3m, klines_1h, did_rest).
    """
    trend = list(trend_klines_1h or [])
    if not klines:
        return [], trend, False
    need = local_klines_need_rest_refresh(klines, now_ms=now_ms)
    interior = find_all_gap_ranges(klines)
    if not need and not interior:
        return list(klines), trend, False
    sym = str(symbol or "").upper().strip()
    lim3 = max(1, min(int(limit_3m or 1500), 1500))
    did = False
    merged3 = list(klines)
    # Tail page (legacy limit-only clients still work)
    if need:
        try:
            rest3 = await _get_klines_range(
                client, sym, interval="3m", limit=lim3, timeout_s=timeout_s,
            )
            if rest3:
                merged3 = merge_klines_by_ts(merged3, rest3, limit=int(limit_3m or lim3))
                did = True
        except Exception as e:
            logger.warning("[%s] Stale local parquet REST 3m backfill failed: %s", sym, e)
    # All interior + window gaps, paged by start/end
    try:
        filled, attempted, remain = await rest_fill_all_gaps(
            client, sym, merged3, timeout_s=timeout_s, limit=int(limit_3m or lim3),
        )
        merged3 = filled
        did = did or attempted
        if remain:
            logger.warning(
                "[%s] REST returned but gaps remain n=%d (HTTP success != filled)",
                sym, len(remain),
            )
    except Exception as e:
        logger.warning("[%s] REST fill-all-gaps failed: %s", sym, e)
    if not merged3:
        return list(klines), trend, False
    merged1 = trend
    if refresh_1h and int(limit_1h or 0) > 0:
        lim1 = max(1, min(int(limit_1h), 1500))
        try:
            rest1 = await _get_klines_range(
                client, sym, interval="1h", limit=lim1, timeout_s=timeout_s,
            )
            merged1 = merge_klines_by_ts(trend, rest1, limit=int(limit_1h))
        except Exception as e:
            logger.warning("[%s] Stale local parquet REST 1h backfill failed: %s", sym, e)
    ok, r4, r8 = validate_required_windows(merged3)
    logger.warning(
        "[%s] Coverage backfill 3m=%d last_ts=%s window_ok=%s 4h=%s/%s 8h=%s/%s gaps4=%s",
        sym,
        len(merged3),
        kline_open_ts_ms(merged3[-1]) if merged3 else 0,
        ok,
        r4.actual_bars, r4.expected_bars,
        r8.actual_bars, r8.expected_bars,
        r4.gap_count,
    )
    return merged3, merged1, did


def rebuild_htf_from_klines(htf: Any, klines: list[dict[str, Any]] | None) -> Any:
    """Drop synthesized HTF and rebuild from a (hopefully) continuous 3m series."""
    if htf is None:
        return None
    reset = getattr(htf, "reset", None)
    if callable(reset):
        reset()
    else:
        htf.__init__()
    for k in klines or []:
        htf.on_bar(
            timestamp=kline_open_ts_ms(k),
            open_=float((k or {}).get("open") or 0.0),
            high=float((k or {}).get("high") or 0.0),
            low=float((k or {}).get("low") or 0.0),
            close=float((k or {}).get("close") or 0.0),
            volume=kline_base_volume(k),
        )
    return htf


def apply_merged_klines_to_agent(agent: Any, merged: list[dict[str, Any]] | None) -> bool:
    """Write merged 3m into agent memory and rebuild HTF (not append-only)."""
    if agent is None:
        return False
    rows = [dict(k) for k in list(merged or [])]
    try:
        agent._init_klines_3m = rows
    except Exception:
        pass
    htf = None
    try:
        htf = getattr(getattr(agent, "trader", None), "_htf", None)
    except Exception:
        htf = None
    if htf is None:
        return False
    rebuild_htf_from_klines(htf, rows)
    return True


def drop_coverage_hole_if_windows_ok(
    symbol: str,
    klines: list[dict[str, Any]] | None,
    *,
    end_ts: int | None = None,
    htf: Any = None,
) -> bool:
    """Clear latched hole only after event-time 4h+8h are actually complete."""
    if not windows_complete(klines, end_ts=end_ts):
        return False
    if htf is not None:
        try:
            snap = htf.snapshot()
            if not (bool(getattr(snap, "window_4h_ok", False)) and bool(getattr(snap, "window_8h_ok", False))):
                return False
            if int(getattr(snap, "max_gap_bars_4h", 0) or 0) > 1:
                return False
            if int(getattr(snap, "gap_count_4h", 0) or 0) > 0 or int(getattr(snap, "gap_count_8h", 0) or 0) > 0:
                return False
        except Exception:
            return False
    try:
        from engine.orthogonal.runtime import _COVERAGE_HOLE, _HOLE_RECOVERY_STREAK
        sym = str(symbol or "").upper().strip()
        _COVERAGE_HOLE.pop(sym, None)
        _HOLE_RECOVERY_STREAK.pop(sym, None)
    except Exception:
        pass
    return True


def clear_coverage_caches(runtime: Any | None = None) -> None:
    """CLEAR old near-window / breadth caches. Fill without this stays BLOCKED."""
    if runtime is None:
        return
    try:
        runtime.breadth._votes.clear()
    except Exception:
        pass
    try:
        runtime.caches_need_recompute = True
    except Exception:
        pass
    try:
        from engine.orthogonal.runtime import _COVERAGE_HOLE, _LAST_EVENT_TS
        _COVERAGE_HOLE.clear()
        _LAST_EVENT_TS.clear()
    except Exception:
        pass
