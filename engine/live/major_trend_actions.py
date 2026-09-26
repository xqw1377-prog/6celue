"""T0 interrupt + FAST_PROBE emission for a MajorTrend event."""
from __future__ import annotations

import logging
from typing import Any

from engine.orthogonal.constants import DIR_REDUCE, SIDE_LONG, SIDE_SHORT
from engine.orthogonal.major_trend import DIR_DOWN, DIR_UP, MajorTrendSnapshot

logger = logging.getLogger("engine.live.major_trend")


def trend_side(direction: str) -> str:
    d = str(direction or "").upper()
    if d in {DIR_UP, "LONG", "MAJOR_TREND_UP"}:
        return SIDE_LONG
    if d in {DIR_DOWN, "SHORT", "MAJOR_TREND_DOWN"}:
        return SIDE_SHORT
    return ""


def opposite_side(side: str) -> str:
    s = str(side or "").upper()
    if s == SIDE_LONG:
        return SIDE_SHORT
    if s == SIDE_SHORT:
        return SIDE_LONG
    return ""


def apply_t0_interrupt(agents: dict[str, Any], snap: MajorTrendSnapshot) -> dict[str, Any]:
    """Same transaction: stop reverse MR, cancel pending, mark reverse lots."""
    want = trend_side(snap.direction or snap.state)
    opp = opposite_side(want)
    cancelled_pending = 0
    cancelled_intents = 0
    reverse_positions: list[str] = []
    for sym, agent in (agents or {}).items():
        trader = getattr(agent, "trader", None)
        if trader is None:
            continue
        try:
            if hasattr(trader, "abort_open"):
                trader.abort_open(force=True)
                cancelled_pending += 1
        except TypeError:
            try:
                trader.abort_open()
                cancelled_pending += 1
            except Exception:
                pass
        except Exception:
            pass
        pos = getattr(trader, "_position", None)
        if pos is None:
            continue
        side = str(getattr(getattr(pos, "side", None), "value", "") or getattr(pos, "side", "") or "").upper()
        origin = str(getattr(pos, "origin_engine", "") or "").upper()
        if side and opp and side == opp:
            reverse_positions.append(str(sym).upper())
            try:
                from engine.orthogonal.runtime import get_runtime
                get_runtime().book.tighten(
                    str(sym).upper(), side, DIR_REDUCE,
                    reason=f"major_trend_reverse_mr:{snap.event_id}",
                )
            except Exception:
                pass
            if origin in {"", "MR"}:
                logger.info(
                    "[MajorTrend] reverse MR position %s %s event=%s → REDUCE",
                    sym, side, snap.event_id,
                )
    try:
        from engine.live.order_intent import get_store
        store = get_store()
        for it in list(store.all()):
            if not it.is_valid():
                continue
            if str(it.origin_engine or "").upper() != "MR":
                continue
            if bool(it.submit_attempted()):
                continue
            store.mark_status(
                it.intent_id,
                "CANCELLED",
                order_state="CANCELLED",
                emit_event="CANCELLED",
                reason=f"major_trend_t0:{snap.event_id}",
            )
            cancelled_intents += 1
    except Exception:
        pass
    logger.info(
        "[MajorTrend] T0 event=%s dir=%s pending=%d intents=%d reverse=%s",
        snap.event_id, want, cancelled_pending, cancelled_intents, reverse_positions,
    )
    return {
        "event_id": snap.event_id,
        "direction": want,
        "cancelled_pending": cancelled_pending,
        "cancelled_intents": cancelled_intents,
        "reverse_positions": reverse_positions,
    }


async def emit_fast_probes(agents: dict[str, Any], snap: MajorTrendSnapshot) -> list[str]:
    """One FAST_PROBE Intent per aligned symbol per event_id."""
    from engine.orthogonal.runtime import get_runtime, last_permission

    fired: list[str] = []
    rt = get_runtime()
    aligned = {str(x).upper() for x in (snap.aligned_symbols or ())}
    for sym, agent in (agents or {}).items():
        su = str(sym).upper()
        if aligned and su not in aligned:
            continue
        if rt.major_trend.has_probe(su):
            continue
        fn = getattr(agent, "try_major_trend_fast_probe", None)
        if fn is None:
            continue
        try:
            ok = await fn(snap)
        except Exception:
            logger.exception("[MajorTrend] FAST_PROBE failed %s", su)
            continue
        if ok:
            rt.major_trend.mark_probe(su)
            fired.append(su)
            _ = last_permission
    if fired:
        logger.info("[MajorTrend] FAST_PROBE emitted %s event=%s", fired, snap.event_id)
    return fired
