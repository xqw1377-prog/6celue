"""Process-level recoverable order worker.

on_kline persists Intent + enqueues, then returns. This loop owns REST:
claim -> leverage/account/place/protect -> ACK|FAILED|UNKNOWN -> reconcile.

Never place again if SUBMIT_ATTEMPT is already recorded.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Callable

from engine.live.exec_safety import adopt_remaining_qty, flatten_if_exchange_flat, query_position_amt
from engine.live.order_intent import (
    RESUME_EXECUTE,
    RESUME_RECONCILE,
    OrderIntent,
    OrderIntentStore,
    get_store,
    reconstruct_trade_event,
)

logger = logging.getLogger(__name__)

CLAIMER_ID = "order_worker"


def _release_slot(symbol: str) -> None:
    try:
        from engine.live.position_caps import release_open_slot

        release_open_slot(symbol)
    except Exception:
        logger.exception("order_worker release_open_slot failed symbol=%s", symbol)


def _abort_open(agent: Any) -> None:
    try:
        trader = getattr(agent, "trader", None)
        if trader is not None:
            trader.abort_open()
    except Exception:
        logger.exception("order_worker abort_open failed")


def _record(agent: Any, store: OrderIntentStore, **kwargs: Any) -> None:
    rec = getattr(agent, "_record_execution_event", None)
    if callable(rec):
        try:
            rec(**kwargs)
            return
        except Exception:
            pass
    store.emit(**kwargs)


def _exch_order_status(obj: Any) -> str:
    if obj is None:
        return ""
    if isinstance(obj, dict):
        return str(obj.get("status") or "").upper()
    return str(getattr(obj, "status", "") or "").upper()


def _exch_executed_qty(obj: Any) -> float:
    if obj is None:
        return 0.0
    raw = 0.0
    if isinstance(obj, dict):
        raw = obj.get("executedQty", obj.get("executed_qty", 0.0))
    else:
        raw = getattr(obj, "executed_qty", 0.0)
    try:
        return float(raw or 0.0)
    except (TypeError, ValueError):
        return 0.0


class OrderWorker:
    """One worker per process. In-memory queue + disk resume."""

    def __init__(
        self,
        store: OrderIntentStore,
        *,
        agents: dict[str, Any] | None = None,
        client: Any = None,
        claimer: str = CLAIMER_ID,
    ) -> None:
        self.store = store
        self.agents: dict[str, Any] = agents if agents is not None else {}
        self.client = client
        self.claimer = str(claimer or CLAIMER_ID)
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._wakeup = asyncio.Event()
        self._started = False
        self._task: asyncio.Task | None = None
        self._inflight: set[str] = set()

    def bind_agents(self, agents: dict[str, Any]) -> None:
        self.agents = agents

    def enqueue(self, intent: OrderIntent | str) -> None:
        iid = intent.intent_id if isinstance(intent, OrderIntent) else str(intent or "").strip()
        if not iid:
            return
        try:
            self._queue.put_nowait(iid)
        except Exception:
            pass
        self._wakeup.set()

    def attach_agent(self, intent: OrderIntent, agent: Any) -> None:
        if agent is None:
            return
        sym = str(intent.symbol or getattr(agent, "symbol", "") or "").upper()
        if sym:
            self.agents[sym] = agent

    def resolve_agent(self, intent: OrderIntent) -> Any | None:
        sym = str(intent.symbol or "").upper()
        if not sym:
            return None
        return self.agents.get(sym)

    def _void_shadow(self, it: OrderIntent, *, reason: str) -> None:
        try:
            self.store.mark_status(
                it.intent_id, "SHADOW", order_state="SHADOW",
                emit_event="SHADOW_VOID", reason=reason,
            )
        except Exception:
            logger.exception("order_worker shadow void failed intent=%s", it.intent_id)

    def _should_enqueue(self, it: OrderIntent) -> tuple[bool, str]:
        from engine.live.exec_safety import (
            event_mode_blocks_opens,
            fast_trend_entry_blocks_intent,
            final_open_gate_blocks,
            intent_is_reduce_only,
            kill_switch_blocks_intent,
            shadow_blocks_intent,
        )

        if shadow_blocks_intent(it):
            logger.warning(
                "[OrderWorker] shadow skip new TREND risk intent=%s symbol=%s",
                it.intent_id,
                it.symbol,
            )
            return False, "TREND_SHADOW"
        blocked_ft, why_ft = fast_trend_entry_blocks_intent(it)
        if blocked_ft:
            logger.warning(
                "[OrderWorker] FAST_TREND entry blocked intent=%s symbol=%s reason=%s",
                it.intent_id,
                it.symbol,
                why_ft,
            )
            return False, why_ft
        sw = None
        sd: Any = None
        agent = self.resolve_agent(it)
        if agent is not None:
            sw = getattr(agent, "state_writer", None)
            if sw is not None:
                sd = getattr(sw, "_dir", None)
        if sw is None:
            for ag in self.agents.values():
                sw = getattr(ag, "state_writer", None)
                if sw is not None:
                    sd = getattr(sw, "_dir", None)
                    break
        if sw is not None:
            blocked, why = kill_switch_blocks_intent(it, state_writer=sw, state_dir=sd)
            if blocked:
                logger.warning(
                    "[OrderWorker] kill-switch skip unsubmitted intent=%s symbol=%s reason=%s",
                    it.intent_id,
                    it.symbol,
                    why,
                )
                try:
                    self.store.mark_status(
                        it.intent_id, "FAILED", order_state="FAILED",
                        emit_event="OPEN_FAIL", reason=f"KillSwitch:{why}",
                    )
                except Exception:
                    pass
                return False, why
        if intent_is_reduce_only(it):
            return True, ""
        # An order already sent, or one whose result is unknown, stays on reconcile.
        if it.submit_attempted() or str(it.status or "").upper() in RESUME_RECONCILE:
            pass
        else:
            snap_pause = it.evt_snapshot if isinstance(it.evt_snapshot, dict) else {}
            pause_action = ""
            try:
                from engine.live.impulse_switch_pause import candidate_action
                pause_action = candidate_action(
                    str(snap_pause.get("entry_source") or ""),
                    str(it.side or snap_pause.get("side") or ""),
                    str(snap_pause.get("impulse_switch_side") or ""),
                )
            except Exception:
                logger.exception("order_worker impulse switch pause check failed intent=%s", it.intent_id)
                pause_action = ""
            if pause_action == "would_pause":
                try:
                    from engine.live.impulse_switch_pause import record_pause
                    record_pause(
                        signal_id=str(it.signal_id or ""),
                        symbol=str(it.symbol or ""),
                        side=str(it.side or ""),
                        entry_source=str(snap_pause.get("entry_source") or ""),
                        switch_side=str(snap_pause.get("impulse_switch_side") or ""),
                        path="order_worker",
                        state_dir=sd or getattr(self.store, "state_dir", None),
                        would_pause=True,
                    )
                except Exception:
                    logger.exception("order_worker would_pause shadow failed intent=%s", it.intent_id)
            if pause_action == "pause":
                logger.warning(
                    "[OrderWorker] impulse-switch pause intent=%s symbol=%s",
                    it.intent_id,
                    it.symbol,
                )
                return False, "IMPULSE_SWITCH_PAUSE"
        blocked_m, why_m = event_mode_blocks_opens(
            state_writer=sw,
            state_dir=sd,
            event_mode=str(getattr(agent, "event_mode", "") or "") if agent is not None else "",
        )
        if blocked_m:
            logger.warning(
                "[OrderWorker] event-mode skip unsubmitted intent=%s symbol=%s reason=%s",
                it.intent_id,
                it.symbol,
                why_m,
            )
            try:
                self.store.mark_status(
                    it.intent_id, "FAILED", order_state="FAILED",
                    emit_event="OPEN_FAIL", reason=why_m,
                )
            except Exception:
                pass
            return False, why_m
        if sw is not None:
            try:
                from engine.live.mr_cluster import (
                    evaluate_mr_cluster,
                    planned_stop_risk_usd,
                )
                from engine.orthogonal.directional_guard import check_open as _p0_open

                snap = it.evt_snapshot if isinstance(it.evt_snapshot, dict) else {}
                src = str(it.origin_engine or snap.get("engine_source") or "MR").upper().strip() or "MR"
                side_n = str(it.side or snap.get("side") or "").upper()
                wallet_now = 0.0
                try:
                    bal = getattr(getattr(sw, "_state", None), "balance", None)
                    wallet_now = float(getattr(bal, "total_balance", 0.0) or 0.0) if bal else 0.0
                except (TypeError, ValueError, AttributeError):
                    wallet_now = 0.0
                ok_g, why_g = _p0_open(
                    side=side_n,
                    engine_source=src,
                    entry_mode=str(it.entry_mode or snap.get("entry_mode") or ""),
                    is_add=False,
                )
                if not ok_g:
                    logger.warning(
                        "[OrderWorker] p0 skip unsubmitted intent=%s symbol=%s reason=%s",
                        it.intent_id, it.symbol, why_g,
                    )
                    return False, str(why_g or "P0_BLOCK")
                qty = float(it.quantity or snap.get("quantity") or 0.0)
                entry = float(snap.get("entry_price") or 0.0)
                stop = float(snap.get("stop_loss") or 0.0)
                lev = int(float(snap.get("target_leverage") or snap.get("actual_exchange_leverage") or 0) or 0)
                if lev <= 0 and agent is not None:
                    try:
                        lev = int(getattr(agent, "leverage", 0) or 0)
                    except (TypeError, ValueError):
                        lev = 0
                from engine.orthogonal.directional_guard import open_risk_multiplier

                risk_mult = float(open_risk_multiplier({
                    "entry_mode": it.entry_mode or snap.get("entry_mode"),
                    "entry_source": snap.get("entry_source"),
                    "sizing_source": snap.get("sizing_source"),
                    "rs_fill": snap.get("rs_fill"),
                }))
                new_stop_risk = planned_stop_risk_usd(
                    entry=entry,
                    stop=stop,
                    qty=qty,
                    wallet=wallet_now,
                    leverage=lev,
                    cap_to_unit=True,
                    risk_mult=risk_mult,
                )
                if new_stop_risk <= 0:
                    return False, "MrCluster:risk_unknown"
                if qty <= 0:
                    try:
                        self.store.update(it.intent_id, risk_usd=new_stop_risk)
                    except Exception:
                        pass
                ok_c, why_c = evaluate_mr_cluster(
                    symbol=str(it.symbol or "").upper(),
                    side=side_n,
                    engine=src,
                    new_stop_risk=new_stop_risk,
                    state_writer=sw,
                    wallet=wallet_now,
                    entry=entry,
                    stop=stop,
                    leverage=lev,
                    risk_mult=risk_mult,
                )
                if not ok_c:
                    logger.warning(
                        "[OrderWorker] mr_cluster skip unsubmitted intent=%s symbol=%s reason=%s",
                        it.intent_id, it.symbol, why_c,
                    )
                    return False, str(why_c or "MrCluster")
            except Exception as e:
                logger.exception("order_worker final gate failed intent=%s", it.intent_id)
                return False, f"FINAL_GATE_FAILED:{type(e).__name__}"
        extra_block, extra_why = final_open_gate_blocks(it, state_writer=sw, agent=agent)
        if extra_block:
            logger.warning(
                "[OrderWorker] final gate skip unsubmitted intent=%s symbol=%s reason=%s",
                it.intent_id, it.symbol, extra_why,
            )
            return False, extra_why
        return True, ""

    async def resume_from_disk(self) -> None:
        rows = self.store.resume_rows()
        for it in rows:
            st = str(it.status or "").upper()
            if it.submit_attempted() or st in RESUME_RECONCILE:
                logger.warning(
                    "[OrderWorker] resume reconcile-only intent=%s symbol=%s status=%s order_state=%s",
                    it.intent_id,
                    it.symbol,
                    it.status,
                    it.order_state,
                )
                self.enqueue(it)
                continue
            if st in RESUME_EXECUTE:
                ok, why = self._should_enqueue(it)
                if not ok:
                    logger.warning(
                        "[OrderWorker] resume execute blocked intent=%s reason=%s",
                        it.intent_id,
                        why,
                    )
                    if why == "TREND_SHADOW":
                        self._void_shadow(it, reason="resume_shadow_void")
                    elif why == "IMPULSE_SWITCH_PAUSE":
                        self._close_unsent_pause(it)
                    continue
                logger.warning(
                    "[OrderWorker] resume execute intent=%s symbol=%s status=%s",
                    it.intent_id,
                    it.symbol,
                    it.status,
                )
                self.enqueue(it)

    async def run_forever(self) -> None:
        self._started = True
        try:
            await self.resume_from_disk()
        except Exception:
            logger.exception("order_worker resume_from_disk failed")
        while True:
            try:
                try:
                    iid = await asyncio.wait_for(self._queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    await self._idle_tick()
                    continue
                if not iid:
                    continue
                if iid in self._inflight:
                    continue
                self._inflight.add(iid)
                try:
                    await self.process_intent(iid)
                finally:
                    self._inflight.discard(iid)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("order_worker loop error")
                await asyncio.sleep(0.25)

    async def _idle_tick(self) -> None:
        try:
            for it in self.store.resume_rows():
                iid = str(getattr(it, "intent_id", "") or "")
                if not iid or iid in self._inflight:
                    continue
                ok, why = self._should_enqueue(it)
                if not ok:
                    if why == "TREND_SHADOW":
                        self._void_shadow(it, reason="idle_shadow_void")
                    elif why == "IMPULSE_SWITCH_PAUSE":
                        self._close_unsent_pause(it)
                    continue
                self.enqueue(it)
        except Exception:
            logger.exception("order_worker idle resume scan failed")
        client = self.client
        if client is None:
            for ag in list(self.agents.values()):
                client = getattr(ag, "client", None)
                if client is not None:
                    break
        if client is not None:
            try:
                fn = getattr(client, "maybe_resync_time", None)
                if callable(fn):
                    await fn()
            except Exception:
                pass

    async def process_intent(self, intent_id: str) -> OrderIntent | None:
        it = self.store.get(intent_id)
        if it is None:
            return None
        if it.is_terminal():
            return it
        claimed = self.store.claim(it.intent_id, self.claimer)
        if claimed is None:
            return self.store.get(it.intent_id)
        it = claimed
        agent = self.resolve_agent(it)
        if it.submit_attempted() or str(it.status or "").upper() in RESUME_RECONCILE:
            return await self.reconcile(it, agent)
        kind = str((it.evt_snapshot or {}).get("intent_kind") or it.entry_mode or "")
        reduce_only = bool((it.evt_snapshot or {}).get("reduce_only")) or kind.startswith(
            ("DELEVERAGE", "E4_", "E1_", "E3_", "OPPOSITE_CLOSE", "TREND_EXIT")
        )
        if not reduce_only:
            ok, why = self._should_enqueue(it)
            if not ok:
                if why == "TREND_SHADOW":
                    return self.store.mark_status(
                        it.intent_id, "SHADOW", order_state="SHADOW",
                        emit_event="SHADOW_VOID", reason="execute_shadow_block",
                    )
                if why == "IMPULSE_SWITCH_PAUSE":
                    return self._close_unsent_pause(it, agent)
                return self.fail_closed(it, agent, reason=f"FINAL_GATE:{why}")
        if reduce_only:
            return await self.execute_close(it, agent)
        return await self.execute(it, agent)

    async def execute_close(self, intent: OrderIntent, agent: Any | None) -> OrderIntent | None:
        """Worker-owned reduce-only REST. Never flatten local state on residual size."""
        cli = self.client or (getattr(agent, "client", None) if agent is not None else None)
        if cli is None or not hasattr(cli, "close_position"):
            return self.store.mark_status(
                intent.intent_id, "UNKNOWN", order_state="UNKNOWN",
                emit_event="CLOSE_UNKNOWN", reason="no_client",
            )
        try:
            sent = await self._submit_close(cli, intent, agent)
        except Exception as e:
            return self.store.mark_status(
                intent.intent_id, "UNKNOWN", order_state="UNKNOWN",
                emit_event="CLOSE_UNKNOWN", reason=f"close_exc:{type(e).__name__}",
            )
        if sent is not None and sent.status in {"DEDUPED", "REFUSED"}:
            # Another exit owns this position (or the leg is ambiguous): nothing sent, retry later.
            logger.info("[OrderWorker] close intent=%s deferred: %s %s", intent.intent_id, sent.status, sent.why)
            return intent
        ok, why = await flatten_if_exchange_flat(cli, agent, intent.symbol)
        if not ok:
            return self.store.mark_status(
                intent.intent_id, "UNKNOWN", order_state="UNKNOWN",
                emit_event="CLOSE_UNKNOWN", reason=str(why or "CLOSE_NOT_FLAT")[:160],
            )
        return self.store.mark_status(
            intent.intent_id, "ACK", order_state="ACK",
            emit_event="CLOSE_ACK", reason="worker_close_flat",
        )

    def _exit_state_dir(self, agent: Any | None) -> Any:
        sw = getattr(agent, "state_writer", None) if agent is not None else None
        if sw is None:
            for ag in self.agents.values():
                sw = getattr(ag, "state_writer", None)
                if sw is not None:
                    break
        sd = getattr(sw, "_dir", None) if sw is not None else None
        return sd or getattr(self.store, "state_dir", None)

    async def _submit_close(self, cli: Any, intent: OrderIntent, agent: Any | None = None) -> Any:
        from engine.live.protection_sm import guarded_close

        snap = intent.evt_snapshot if isinstance(intent.evt_snapshot, dict) else {}
        qty_intent = 0.0
        try:
            qty_intent = float(intent.quantity or snap.get("quantity") or 0.0)
        except (TypeError, ValueError):
            qty_intent = 0.0
        if qty_intent > 1e-12:
            pos_ok, _amt = await query_position_amt(cli, intent.symbol)
            if not pos_ok:
                raise RuntimeError("position_unknown_before_reduce")
        kind = str(snap.get("intent_kind") or intent.entry_mode or "CLOSE")
        return await guarded_close(
            cli,
            self._exit_state_dir(agent),
            intent.symbol,
            str(intent.side or ""),
            reason=f"WORKER:{kind}:{intent.intent_id}"[:160],
            coid=str(intent.client_order_id or ""),
            quantity=qty_intent if qty_intent > 1e-12 else None,
        )

    async def execute(self, intent: OrderIntent, agent: Any | None) -> OrderIntent | None:
        if agent is None:
            logger.warning("[OrderWorker] no agent for %s — defer", intent.symbol)
            return intent
        latest = self.store.get(intent.intent_id) or intent
        if latest.submit_attempted():
            if str(latest.order_state or "").upper() == "ACK" or str(latest.status or "").upper() == "ACK":
                return latest
            return await self.reconcile(latest, agent)
        evt = reconstruct_trade_event(intent.evt_snapshot)
        evt_side = str(intent.side or "").upper()
        try:
            await agent._handle_open_after_permit(evt, evt_side=evt_side, symbol_upper=str(intent.symbol or "").upper())
        except asyncio.CancelledError:
            return await self.on_cancelled(intent.intent_id, agent)
        except Exception as e:
            latest = self.store.get(intent.intent_id) or intent
            if latest.submit_attempted():
                self.store.mark_status(
                    intent.intent_id,
                    "UNKNOWN",
                    order_state="UNKNOWN",
                    emit_event="ORDER_SUBMIT_UNKNOWN",
                    reason=f"execute_exc:{type(e).__name__}",
                )
                return await self.reconcile(self.store.get(intent.intent_id) or latest, agent)
            return self.fail_closed(intent, agent, reason=f"TRY_OPEN_FAIL:{e}")
        latest = self.store.get(intent.intent_id) or intent
        opened = bool(getattr(getattr(agent, "state", None), "position_open", False))
        placed = bool(latest.submit_attempted())
        # Never ACK a last-mile fail: stale position_open or a leftover ACK
        # mark without SUBMIT_ATTEMPT used to latch the 4h signal as filled.
        if opened and not placed:
            return self.fail_closed(latest, agent, reason="TRY_OPEN_FAIL:opened_without_submit")
        if (opened and placed) or (placed and str(latest.order_state or "").upper() == "ACK"):
            out = self.store.mark_status(
                intent.intent_id,
                "ACK",
                order_state="ACK",
                reservation_owned=False,
                emit_event="POSITION_RECONCILED",
                reason="worker_execute_ack",
            )
            # Position now occupies a real slot (live agent / exchange book);
            # drop the advisory reservation to avoid transient double-count.
            _release_slot(intent.symbol)
            return out
        if latest.submit_attempted() and str(latest.order_state or "").upper() not in {"ACK", "FAILED", "CANCELLED"}:
            self.store.mark_status(
                intent.intent_id,
                "UNKNOWN",
                order_state="UNKNOWN",
                emit_event="ORDER_SUBMIT_UNKNOWN",
                reason="execute_returned_without_ack",
            )
            return await self.reconcile(self.store.get(intent.intent_id) or latest, agent)
        return self.fail_closed(intent, agent, reason="TRY_OPEN_FAIL:phase_returned")

    def _close_unsent_pause(self, intent: OrderIntent, agent: Any | None = None) -> OrderIntent | None:
        """Reject a stamped new open that has not been sent. Do not touch a sent order."""
        latest = self.store.get(intent.intent_id) or intent
        if latest.submit_attempted() or str(latest.status or "").upper() in RESUME_RECONCILE:
            return latest
        if agent is None:
            agent = self.resolve_agent(latest)
        trader = getattr(agent, "trader", None) if agent is not None else None
        if trader is not None:
            try:
                trader.abort_open(force=True)
            except Exception:
                logger.exception("order_worker pause abort_open failed intent=%s", latest.intent_id)
            pos = getattr(trader, "_position", None)
            confirmed = bool(getattr(pos, "confirmed", False)) if pos is not None else False
            if not confirmed:
                try:
                    if getattr(agent, "state", None) is not None:
                        agent.state.position_open = False
                except Exception:
                    pass
        try:
            from engine.live.confirm_queue import drop_item

            drop_item(str(latest.signal_id or ""), getattr(self.store, "state_dir", None))
        except Exception:
            logger.exception("order_worker pause drop_item failed intent=%s", latest.intent_id)
        if latest.reservation_owned:
            _release_slot(latest.symbol)
        try:
            from engine.live.impulse_switch_pause import record_pause
            from engine.live.portfolio_risk_budget import release_reserved_unsent

            sw = getattr(agent, "state_writer", None) if agent is not None else None
            state_dir = getattr(sw, "_dir", None) if sw is not None else getattr(self.store, "state_dir", None)
            snap = latest.evt_snapshot if isinstance(latest.evt_snapshot, dict) else {}
            record_pause(
                signal_id=str(latest.signal_id or ""),
                symbol=str(latest.symbol or ""),
                side=str(latest.side or ""),
                entry_source=str(snap.get("entry_source") or ""),
                switch_side=str(snap.get("impulse_switch_side") or ""),
                path="order_worker",
                state_dir=state_dir,
            )
            release_reserved_unsent(
                state_dir,
                symbol=str(latest.symbol or ""),
                side=str(latest.side or ""),
                keys=[
                    str(latest.client_order_id or ""),
                    str(getattr(agent, "_risk_key", "") or ""),
                ],
            )
        except Exception:
            logger.exception("order_worker pause release reservation failed intent=%s", latest.intent_id)
        return self.store.mark_status(
            latest.intent_id,
            "FAILED",
            order_state="FAILED",
            reservation_owned=False,
            emit_event="OPEN_FAIL",
            reason="IMPULSE_SWITCH_PAUSE",
        )

    def fail_closed(self, intent: OrderIntent, agent: Any | None, *, reason: str) -> OrderIntent | None:
        _abort_open(agent)
        if not intent.submit_attempted():
            try:
                from engine.live.confirm_queue import release_unsubmitted_claim

                release_unsubmitted_claim(
                    str(intent.signal_id or ""),
                    reason=str(reason or "PRE_SUBMIT_FAIL")[:400],
                )
            except Exception:
                logger.exception(
                    "order_worker release_unsubmitted_claim failed signal_id=%s",
                    intent.signal_id,
                )
        if agent is not None:
            try:
                if getattr(agent, "state", None) is not None:
                    agent.state.position_open = False
            except Exception:
                pass
        if intent.reservation_owned:
            _release_slot(intent.symbol)
        out = self.store.mark_status(
            intent.intent_id,
            "FAILED",
            order_state="FAILED",
            reservation_owned=False,
            emit_event="OPEN_FAIL",
            reason=reason,
        )
        return out

    async def on_cancelled(self, intent_id: str, agent: Any | None) -> OrderIntent | None:
        latest = self.store.get(intent_id)
        if latest is None:
            return None
        if latest.submit_attempted():
            self.store.mark_status(
                intent_id,
                "UNKNOWN",
                order_state="UNKNOWN",
                emit_event="ORDER_SUBMIT_UNKNOWN",
                reason="cancelled_after_submit_attempt",
            )
            return await self.reconcile(self.store.get(intent_id) or latest, agent)
        _abort_open(agent)
        if latest.reservation_owned:
            _release_slot(latest.symbol)
        return self.store.mark_status(
            intent_id,
            "CANCELLED",
            order_state="CANCELLED",
            reservation_owned=False,
            emit_event="CANCELLED",
            reason="cancelled_before_submit_attempt",
        )

    def cancel_before_submit(self, intent_id: str, agent: Any | None = None) -> OrderIntent | None:
        """Synchronous cancel matrix: no SUBMIT_ATTEMPT -> CANCELLED + release."""
        latest = self.store.get(intent_id)
        if latest is None:
            return None
        if latest.submit_attempted():
            return self.store.mark_status(
                intent_id,
                "UNKNOWN",
                order_state="UNKNOWN",
                emit_event="ORDER_SUBMIT_UNKNOWN",
                reason="cancel_after_submit_attempt",
            )
        _abort_open(agent)
        if latest.reservation_owned:
            _release_slot(latest.symbol)
        return self.store.mark_status(
            intent_id,
            "CANCELLED",
            order_state="CANCELLED",
            reservation_owned=False,
            emit_event="CANCELLED",
            reason="cancelled_before_submit_attempt",
        )

    async def reconcile(self, intent: OrderIntent, agent: Any | None) -> OrderIntent | None:
        from engine.live.exec_safety import classify_open_reconcile

        _record(
            agent,
            self.store,
            stage="order",
            event="RECONCILE_STARTED",
            reason=intent.client_order_id,
            side=intent.side,
            client_order_id=intent.client_order_id,
            symbol=intent.symbol,
        )
        client = self.client or (getattr(agent, "client", None) if agent is not None else None)
        order_obj: Any = None
        query_successes = 0
        query_failures = 0
        pos_ok = False
        amt = 0.0
        if client is not None:
            lookup = getattr(client, "lookup_filled_order_by_client_id", None)
            if callable(lookup):
                try:
                    order_obj = await lookup(intent.symbol, intent.client_order_id)
                    query_successes += 1
                except Exception as e:
                    logger.warning("[OrderWorker] reconcile lookup failed: %s", e)
                    query_failures += 1
                    order_obj = None
            if order_obj is None:
                get_all = getattr(client, "get_all_orders", None)
                if callable(get_all):
                    try:
                        rows = await get_all(intent.symbol, limit=80)
                        query_successes += 1
                    except Exception as e:
                        logger.warning("[OrderWorker] reconcile get_all_orders failed: %s", e)
                        query_failures += 1
                        rows = []
                    coid = str(intent.client_order_id or "").strip()
                    for o in rows or []:
                        if not isinstance(o, dict):
                            continue
                        if str(o.get("clientOrderId", "") or "").strip() != coid:
                            continue
                        order_obj = o
                        break
            get_pos = getattr(client, "get_position", None)
            if callable(get_pos):
                try:
                    pos_ok, amt = await query_position_amt(client, intent.symbol)
                    if pos_ok:
                        query_successes += 1
                    else:
                        query_failures += 1
                except Exception as e:
                    logger.warning("[OrderWorker] reconcile get_position failed: %s", e)
                    query_failures += 1
                    pos_ok = False
        if query_successes <= 0:
            logger.warning(
                "[OrderWorker] reconcile inconclusive intent=%s symbol=%s failures=%d; keeping UNKNOWN",
                intent.intent_id,
                intent.symbol,
                query_failures,
            )
            return self.store.mark_status(
                intent.intent_id,
                "UNKNOWN",
                order_state="UNKNOWN",
                emit_event="RECONCILE_DEFERRED",
                reason="ALL_QUERIES_FAILED",
            )
        action = classify_open_reconcile(
            order_status=_exch_order_status(order_obj),
            executed_qty=_exch_executed_qty(order_obj),
            position_amt=amt if pos_ok else None,
            position_query_ok=pos_ok,
        )
        st = _exch_order_status(order_obj)
        if action == "ACK":
            _record(
                agent,
                self.store,
                stage="order",
                event="ORDER_FOUND",
                reason="reconcile",
                side=intent.side,
                client_order_id=intent.client_order_id,
                symbol=intent.symbol,
            )
            if agent is not None:
                try:
                    agent.state.position_open = True
                except Exception:
                    pass
                sync = getattr(agent, "sync_position_from_exchange", None)
                if callable(sync):
                    try:
                        await sync()
                    except Exception:
                        pass
            out = self.store.mark_status(
                intent.intent_id,
                "ACK",
                order_state="ACK",
                reservation_owned=False,
                emit_event="POSITION_RECONCILED",
                reason="ORDER_FOUND",
            )
            _release_slot(intent.symbol)
            return out
        if action == "FAILED":
            _record(
                agent,
                self.store,
                stage="order",
                event="ORDER_NOT_FOUND",
                reason="reconcile",
                side=intent.side,
                client_order_id=intent.client_order_id,
                symbol=intent.symbol,
            )
            _abort_open(agent)
            _release_slot(intent.symbol)
            return self.store.mark_status(
                intent.intent_id,
                "FAILED",
                order_state="FAILED",
                reservation_owned=False,
                emit_event="ORDER_NOT_FOUND",
                reason="ORDER_NOT_FOUND",
            )
        if st == "PARTIALLY_FILLED" or (pos_ok and abs(amt) > 1e-12):
            adopt_remaining_qty(agent, amt)
            sync = getattr(agent, "sync_position_from_exchange", None) if agent is not None else None
            if callable(sync):
                try:
                    await sync()
                except Exception:
                    pass
        return self.store.mark_status(
            intent.intent_id,
            "UNKNOWN",
            order_state="UNKNOWN",
            emit_event="RECONCILE_DEFERRED",
            reason=f"OPEN_NOT_ACK:{st or 'NO_ORDER'}"[:160],
        )


_WORKER: OrderWorker | None = None


def get_worker() -> OrderWorker | None:
    return _WORKER


def configure_worker(
    store: OrderIntentStore | None = None,
    *,
    agents: dict[str, Any] | None = None,
    client: Any = None,
    state_dir: Any = None,
    persist: Callable[..., None] | None = None,
) -> OrderWorker:
    global _WORKER
    st = store or get_store(state_dir=state_dir, persist=persist)
    if _WORKER is None:
        _WORKER = OrderWorker(st, agents=agents, client=client)
    else:
        _WORKER.store = st
        if agents is not None:
            _WORKER.bind_agents(agents)
        if client is not None:
            _WORKER.client = client
    return _WORKER


def reset_worker() -> None:
    global _WORKER
    _WORKER = None


def enqueue_open_intent(intent: OrderIntent, *, agent: Any = None) -> None:
    w = get_worker()
    if w is None:
        w = configure_worker()
    if agent is not None:
        w.attach_agent(intent, agent)
    w.enqueue(intent)


def start_order_worker_task(
    *,
    agents: dict[str, Any],
    state_writer: Any = None,
    client: Any = None,
    state_dir: Any = None,
) -> asyncio.Task:
    persist = None
    if state_writer is not None:
        rec = getattr(state_writer, "record_execution_event", None)
        if callable(rec):
            persist = rec
    sd = state_dir
    if sd is None and state_writer is not None:
        sd = getattr(state_writer, "_dir", None)
    store = get_store(state_dir=sd, persist=persist)
    worker = configure_worker(store, agents=agents, client=client)
    task = asyncio.create_task(worker.run_forever(), name="v5-order-worker")
    worker._task = task
    logger.warning("[OrderWorker] started process-level worker")
    return task
