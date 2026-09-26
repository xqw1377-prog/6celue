"""DecisionEngine v2 handover: cancel MR work, flatten opposites, adopt same-side.

Does not generate TREND entry signals. Trend Engine may open only after
the close barrier is exchange-confirmed flat.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

from engine.orthogonal.constants import SIDE_LONG, SIDE_SHORT
from engine.orthogonal.decision_engine import (
    DE_CANDIDATE,
    DE_CLOSING,
    DecisionV2,
    PositionView,
    close_client_order_id,
)
from engine.orthogonal.major_trend import MajorTrendSnapshot

logger = logging.getLogger("engine.live.decision_handover")


def collect_position_views(agents: dict[str, Any]) -> list[PositionView]:
    out: list[PositionView] = []
    for sym, agent in (agents or {}).items():
        trader = getattr(agent, "trader", None)
        pos = getattr(trader, "_position", None) if trader is not None else None
        if pos is None:
            continue
        try:
            qty = abs(float(getattr(pos, "position_qty", 0.0) or getattr(pos, "qty", 0.0) or 0.0))
        except Exception:
            qty = 0.0
        if qty <= 1e-12:
            continue
        side = str(getattr(getattr(pos, "side", None), "value", "") or getattr(pos, "side", "") or "").upper()
        if side not in {SIDE_LONG, SIDE_SHORT}:
            continue
        out.append(
            PositionView(
                symbol=str(sym).upper(),
                side=side,
                qty=qty,
                origin_engine=str(getattr(pos, "origin_engine", "") or getattr(pos, "engine_source", "") or ""),
                owner_engine=str(getattr(pos, "owner_engine", "") or ""),
            )
        )
    return out


def cancel_mr_work(agents: dict[str, Any], dec: DecisionV2) -> dict[str, int]:
    """Cancel MR pending + unsubmitted intents. Same-direction unfilled MR also cancelled."""
    policy = str(dec.mr_pending_policy or "")
    if policy not in {"CANCEL_ALL", "CANCEL_REVERSE"}:
        return {"pending": 0, "intents": 0}
    want = str(dec.direction or "").upper()
    pending = 0
    intents = 0
    for agent in (agents or {}).values():
        trader = getattr(agent, "trader", None)
        if trader is None:
            continue
        sig_side = str(
            getattr(getattr(trader, "_pending_signal_side", None), "value", "")
            or getattr(trader, "_pending_signal_side", "")
            or ""
        ).upper()
        if policy == "CANCEL_REVERSE" and want and sig_side in {want, ""}:
            continue
        try:
            trader.abort_open(force=True)
            pending += 1
        except TypeError:
            try:
                trader.abort_open()
                pending += 1
            except Exception:
                pass
        except Exception:
            pass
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
            if policy == "CANCEL_REVERSE" and want and str(it.side or "").upper() == want:
                continue
            store.mark_status(
                it.intent_id,
                "CANCELLED",
                order_state="CANCELLED",
                emit_event="CANCELLED",
                reason=f"decision_v2:{dec.decision_id}:{dec.trend_event_id}",
            )
            intents += 1
    except Exception:
        logger.exception("cancel_mr_work intents")
    return {"pending": pending, "intents": intents}


def adopt_same_direction(
    agents: dict[str, Any],
    dec: DecisionV2,
    *,
    state_dir: Path | None = None,
) -> list[dict[str, Any]]:
    from engine.orthogonal.runtime import get_runtime

    if dec.same_direction_position_policy != "ADOPT_OR_RESIZE":
        return []
    want = str(dec.direction or "").upper()
    if want not in {SIDE_LONG, SIDE_SHORT}:
        return []
    rt = get_runtime()
    de = getattr(rt, "decision", None)
    if de is not None and de.already_adopted(dec.trend_event_id):
        return []
    rows: list[dict[str, Any]] = []
    for sym, agent in (agents or {}).items():
        trader = getattr(agent, "trader", None)
        pos = getattr(trader, "_position", None) if trader is not None else None
        if pos is None:
            continue
        side = str(getattr(getattr(pos, "side", None), "value", "") or getattr(pos, "side", "") or "").upper()
        if side != want:
            continue
        origin = str(getattr(pos, "origin_engine", "") or getattr(pos, "engine_source", "") or "MR")
        old_owner = str(getattr(pos, "owner_engine", "") or origin)
        try:
            setattr(pos, "owner_engine", "TREND")
            setattr(pos, "engine_source", "TREND")
        except Exception:
            pass
        row = {
            "event": "POSITION_ADOPTED_BY_TREND",
            "ts": time.time(),
            "position_id": f"{str(sym).upper()}|{side}|{dec.trend_event_id}",
            "symbol": str(sym).upper(),
            "side": side,
            "origin_engine": origin,
            "owner_engine": "TREND",
            "trend_event_id": dec.trend_event_id,
            "adopted_at": time.time(),
            "old_protection_policy": old_owner,
            "new_protection_policy": "TREND",
            "decision_id": dec.decision_id,
        }
        rows.append(row)
        try:
            lot = rt.lots.get(str(sym).upper())
            if lot is not None:
                lot.current_position_mode = "TREND"
                lot.fast_transition_id = dec.trend_event_id
                lot.promoted_from = origin
                rt.lots.put(lot)
        except Exception:
            pass
    if de is not None:
        de.mark_adopted(dec.trend_event_id)
    if rows and state_dir is not None:
        path = Path(state_dir) / "position_adopted_by_trend.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
    if rows:
        logger.info("[DecisionV2] adopted %d same-side lots event=%s", len(rows), dec.trend_event_id)
    return rows


async def flatten_opposite_positions(
    agents: dict[str, Any],
    dec: DecisionV2,
    *,
    client: Any = None,
    snap: MajorTrendSnapshot | None = None,
    state_dir: Path | None = None,
) -> dict[str, Any]:
    """reduce-only close of every non-same-side lot. UNKNOWN ≠ flat."""
    _ = snap
    want = str(dec.direction or "").upper()
    if dec.opposite_position_policy != "CLOSE_ALL":
        return {"closed": [], "unknown": [], "skipped": True}
    from engine.orthogonal.runtime import get_runtime

    rt = get_runtime()
    de = getattr(rt, "decision", None)
    unknown: list[str] = []
    closed: list[str] = []
    for sym, agent in (agents or {}).items():
        su = str(sym).upper()
        trader = getattr(agent, "trader", None)
        pos = getattr(trader, "_position", None) if trader is not None else None
        side = ""
        if pos is not None:
            side = str(getattr(getattr(pos, "side", None), "value", "") or getattr(pos, "side", "") or "").upper()
        # Exit flatten (want NONE) closes everything; trend flatten closes opposite only.
        if want in {SIDE_LONG, SIDE_SHORT} and side == want:
            continue
        if want in {SIDE_LONG, SIDE_SHORT} and side not in {SIDE_LONG, SIDE_SHORT}:
            # no local lot — still query exchange
            pass
        elif want in {SIDE_LONG, SIDE_SHORT} and side and side != want:
            pass
        elif want not in {SIDE_LONG, SIDE_SHORT} and not side:
            continue
        if want in {SIDE_LONG, SIDE_SHORT} and not side:
            # No local lot: do not assume flat; worker must reconcile exchange.
            unknown.append(su)
            continue
        if not side:
            continue
        coid = close_client_order_id(dec.trend_event_id, su)
        if de is not None and de.barrier.close_intents.get(su) == coid:
            continue
        try:
            from engine.trend.live_runner import persist_trend_close_intent

            persist_trend_close_intent(
                event_id=str(dec.trend_event_id or ""),
                symbol=su,
                kind="OPPOSITE_CLOSE",
                state_dir=state_dir,
                side=side,
            )
        except Exception:
            logger.exception("[DecisionV2] persist close intent failed %s", su)
            unknown.append(su)
            continue
        if de is not None:
            de.note_close_intent(su, coid)
        closed.append(su)
        logger.info("[DecisionV2] close intent persisted %s coid=%s", su, coid)
    return {"closed": closed, "unknown": unknown, "skipped": False}


async def apply_decision_handover(
    agents: dict[str, Any],
    dec: DecisionV2,
    *,
    client: Any = None,
    state_dir: Path | None = None,
    snap: MajorTrendSnapshot | None = None,
) -> dict[str, Any]:
    cancel = cancel_mr_work(agents, dec)
    adopted: list[dict[str, Any]] = []
    flat: dict[str, Any] = {"closed": [], "unknown": [], "skipped": True}
    if dec.state in {DE_CLOSING} or dec.barrier_required() or dec.opposite_position_policy == "CLOSE_ALL":
        if dec.state != DE_CANDIDATE:
            flat = await flatten_opposite_positions(
                agents, dec, client=client, snap=snap, state_dir=state_dir,
            )
    if dec.engine == "TREND" and not dec.barrier_required():
        adopted = adopt_same_direction(agents, dec, state_dir=state_dir)
    return {"cancel": cancel, "flatten": flat, "adopted": len(adopted)}
