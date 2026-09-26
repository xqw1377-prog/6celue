"""Dashboard event_state application."""

from __future__ import annotations

import asyncio
import logging
import os
import time

from dashboard.state import EventState, StateWriter
from engine.exception_tracker import EXCEPTION_LOG
from exchange.binance_client import BinanceClient

from engine.live.agent import V5TradingAgent
from engine.live.constants import (
    DISABLE_NEW_OPENS,
    EVENT_ACTIONABLE_MODES,
    EVENT_ENTRY_MAX_SYMBOLS,
    EVENT_ENTRY_NOTIONAL_USD,
    EVENT_STOP_BUFFER_PCT,
    STRATEGY_PARITY_MODE,
)

logger = logging.getLogger(__name__)

async def apply_event_state(
    event_state: EventState,
    agents: dict[str, V5TradingAgent],
    state_writer: StateWriter,
    client: BinanceClient | None,
    dry_run: bool,
) -> EventState:
    current = event_state
    def _event_sig(es: EventState) -> str:
        try:
            return "|".join([
                str(es.mode or ""),
                f"{float(getattr(es, 'updated_at', 0.0) or 0.0):.3f}",
                str(getattr(es, "status", "") or ""),
                str(getattr(es, "requested_by", "") or ""),
                str(getattr(es, "reason", "") or ""),
            ])
        except Exception:
            return ""

    def _persist_event_state(*, write_control: bool) -> None:
        try:
            state_writer._state.event_state = current
            state_writer.flush()
        except Exception as _e:
            EXCEPTION_LOG.record("main.apply_event_state_flush", _e)
        if not write_control:
            return
        try:
            from dashboard.state import write_event_state
            write_event_state(current, state_dir=state_writer._dir)
        except Exception as _e:
            EXCEPTION_LOG.record("main.apply_event_state_write", _e)

    if str(current.mode or "").upper().strip() == "RESTART":
        try:
            from dashboard.state import write_event_state
            now_ts = time.time()
            es = current
            es.mode = "NORMAL"
            es.status = "idle"
            es.message = "restart_requested"
            if not str(es.reason or "").strip():
                es.reason = "Restart:manual"
            es.updated_at = now_ts
            write_event_state(es, state_dir=state_writer._dir)
        except Exception as _e:
            EXCEPTION_LOG.record("main.apply_event_state_write_es", _e)
        try:
            state_writer._state.event_state = current
            state_writer.flush()
        except Exception as _e:
            EXCEPTION_LOG.record("main.apply_event_state_flush_after", _e)
        raise SystemExit(0)
    actionable = (not STRATEGY_PARITY_MODE) and current.mode in EVENT_ACTIONABLE_MODES
    should_execute_now = (not STRATEGY_PARITY_MODE) and current.requested_by == "dashboard" and current.status == "requested"

    def _mark_parity_window(reason: str) -> None:
        try:
            now_ts = time.time()
            state_writer._state.parity_window_start_ts = float(now_ts)
            state_writer._state.parity_window_reason = str(reason or "")[:200]
            state_writer.flush()
        except Exception as e:
            logger.warning("[ParityWindow] failed to persist parity window start after %s: %s", reason, e)

    for agent in agents.values():
        agent.event_mode = current.mode

    if current.mode == "MARK_PARITY_WINDOW" and state_writer is not None:
        _mark_parity_window(f"MARK:{str(current.reason or current.requested_by or 'manual')}")
        current.last_applied_at = time.time()
        current.status = "applied"
        current.message = "parity_window_marked"
        _persist_event_state(write_control=True)
        return current

    if client is None or not actionable:
        prev = getattr(getattr(state_writer, "_state", None), "event_state", None)
        prev_sig = _event_sig(prev) if isinstance(prev, EventState) else ""
        cur_sig = _event_sig(current)
        changed = (not prev_sig) or (prev_sig != cur_sig)
        apply_now = bool(changed or str(getattr(current, "status", "") or "").lower() == "requested" or float(getattr(current, "last_applied_at", 0.0) or 0.0) <= 0.0)
        if apply_now:
            current.last_applied_at = time.time()
            if str(getattr(current, "status", "") or "").lower() == "requested":
                current.status = "applied"
            if not current.message:
                current.message = "mode_applied" if str(getattr(current, "status", "") or "").lower() == "applied" else "mode_observed"
            if STRATEGY_PARITY_MODE and current.mode in EVENT_ACTIONABLE_MODES:
                current.message = f"observe_only:{current.mode}"
            _persist_event_state(write_control=True)
        else:
            state_writer._state.event_state = current
        return current

    actions: list[str] = []
    target_syms: set[str] = set()
    try:
        if isinstance(current.candidate_symbols, list) and current.candidate_symbols:
            target_syms = {str(s).upper().strip() for s in current.candidate_symbols if s}
    except Exception:
        target_syms = set()
    for sym, agent in agents.items():
        try:
            if target_syms and str(sym).upper().strip() not in target_syms:
                continue
            status = agent.get_status()
            if not status.get("position_open"):
                continue
            position_side = str(status.get("position_side", "NONE") or "NONE").upper()
            if position_side == "BUY":
                position_side = "LONG"
            elif position_side == "SELL":
                position_side = "SHORT"
            should_close = current.mode == "PANIC_EXIT"
            if current.mode == "FORCE_LONG" and position_side == "SHORT":
                should_close = True
            if current.mode == "FORCE_SHORT" and position_side == "LONG":
                should_close = True
            if not should_close:
                continue
            actions.append(f"{sym}:{position_side}")
            if dry_run:
                logger.warning("[%s] DRY RUN event action: close due to %s", sym, current.mode)
                if state_writer:
                    state_writer.record_signal(SignalRecord(
                        timestamp=time.time(),
                        symbol=sym,
                        signal_type="EVENT_EXECUTOR",
                        side=current.mode,
                        omega=0.0,
                        entry_price=float(status.get("last_price", 0.0) or 0.0),
                        action="executed",
                        reject_reason=f"dry_run_close:{position_side}",
                    ))
                try:
                    agent.trader.force_flatten()
                    agent.trader.confirm_flatten_complete()
                except Exception as _e:
                    EXCEPTION_LOG.record("main.apply_event_close_flatten", _e)
                agent.state.position_open = False
                continue
            await agent._cancel_orders(context=f"EVENT_CLOSE:{current.mode}", scope="all")
            close_coid = ""
            try:
                close_coid = agent._make_client_order_id("C")
            except Exception:
                close_coid = ""
            result = await client.close_position(sym, client_order_id=close_coid)
            if result and result.error:
                logger.error("[%s] Event close failed under %s: %s", sym, current.mode, result.error)
                actions.append(f"{sym}:close_failed")
            else:
                logger.warning("[%s] Event close executed under %s", sym, current.mode)
                try:
                    setattr(agent, "_last_close_order_id", int(getattr(result, "order_id", 0) or 0) if result else 0)
                    setattr(agent, "_last_close_client_order_id", str(getattr(result, "client_order_id", "") or close_coid))
                except Exception as _e:
                    EXCEPTION_LOG.record("main.apply_event_close_result", _e)
                try:
                    await asyncio.sleep(1.5)
                    lookback_s = float(os.environ.get("TRADE_SYNC_LOOKBACK_SEC", "3600") or 3600)
                    now_ts = time.time()
                    start_ts = max(float(state_writer._state.system_start_time or 0.0), now_ts - lookback_s)
                    added = await _backfill_trade_history_from_exchange(state_writer, client, [sym], start_ts)
                    if added > 0:
                        for t in reversed(state_writer._state.trades):
                            if t.symbol != sym:
                                continue
                            if float(t.closed_at or 0.0) < now_ts - 120:
                                break
                            if not str(getattr(t, "exit_reason_cn", "") or "").strip() or str(getattr(t, "exit_reason_cn", "") or "") == "历史补账":
                                t.exit_reason_cn = f"事件平仓:{current.mode}"
                            if getattr(t, "open_client_order_id", "") in (None, ""):
                                if str(getattr(agent, "_last_open_client_order_id", "") or "").strip():
                                    t.open_client_order_id = str(getattr(agent, "_last_open_client_order_id", "") or "")
                        state_writer.flush()
                except Exception as e:
                    logger.warning("[%s] Event close backfill failed under %s: %s", sym, current.mode, e)
                if state_writer:
                    state_writer.record_signal(SignalRecord(
                        timestamp=time.time(),
                        symbol=sym,
                        signal_type="EVENT_EXECUTOR",
                        side=current.mode,
                        omega=0.0,
                        entry_price=float(status.get("last_price", 0.0) or 0.0),
                        action="executed",
                        reject_reason=f"close:{position_side}",
                    ))
                try:
                    agent.trader.force_flatten()
                    agent.trader.confirm_flatten_complete()
                except Exception as _e:
                    EXCEPTION_LOG.record("main.apply_event_close_flatten_2", _e)
                agent.state.position_open = False
        except Exception as e:
            logger.error("[%s] Event action failed under %s: %s", sym, current.mode, e)

    if current.mode == "PANIC_EXIT" and state_writer is not None:
        _mark_parity_window("PANIC_EXIT")

    if (not DISABLE_NEW_OPENS) and should_execute_now and current.mode in {"FORCE_LONG", "FORCE_SHORT"} and current.ready_to_execute:
        open_side = "BUY" if current.mode == "FORCE_LONG" else "SELL"
        position_side = "LONG" if current.mode == "FORCE_LONG" else "SHORT"
        candidates = list(current.candidate_symbols[:EVENT_ENTRY_MAX_SYMBOLS])
        for sym in candidates:
            agent = agents.get(sym)
            if not agent:
                continue
            try:
                status = agent.get_status()
                if status.get("position_open"):
                    continue
                if dry_run:
                    actions.append(f"{sym}:dry_event_entry_{position_side}")
                    continue
                last_price = float(status.get("last_price", 0.0) or 0.0)
                if last_price <= 0:
                    last_price = float(state_writer._state.agents.get(sym).price if state_writer._state.agents.get(sym) else 0.0)
                if last_price <= 0:
                    continue
                quantity = EVENT_ENTRY_NOTIONAL_USD / last_price
                exchange_info = await client.get_exchange_info(sym)
                if exchange_info:
                    for filter_item in exchange_info.get("filters", []):
                        if filter_item.get("filterType") == "LOT_SIZE":
                            step_size = float(filter_item.get("stepSize", 0.00001) or 0.00001)
                            quantity = round(quantity / step_size) * step_size
                            break
                if quantity <= 0:
                    continue
                open_coid = ""
                try:
                    open_coid = agent._make_client_order_id("O")
                except Exception:
                    open_coid = ""
                order = await client.place_market_order(
                    sym,
                    open_side,
                    quantity,
                    position_side=position_side,
                    client_order_id=open_coid,
                )
                if order.error:
                    logger.error("[%s] Event entry failed under %s: %s", sym, current.mode, order.error)
                    continue
                try:
                    if open_coid:
                        setattr(agent, "_last_open_client_order_id", open_coid)
                except Exception as _e:
                    EXCEPTION_LOG.record("main.apply_event_open_result", _e)
                executed_qty = float(order.executed_qty) if order.executed_qty > 0 else float(quantity)
                entry_price = float(order.avg_price) if order.avg_price and order.avg_price > 0 else last_price
                stop_price = entry_price * (1.0 - EVENT_STOP_BUFFER_PCT) if position_side == "LONG" else entry_price * (1.0 + EVENT_STOP_BUFFER_PCT)
                sl_side = "SELL" if position_side == "LONG" else "BUY"
                sl_coid = ""
                try:
                    sl_coid = agent._make_client_order_id("S")
                except Exception:
                    sl_coid = ""
                sl_order = await client.place_stop_market_order(
                    symbol=sym,
                    side=sl_side,
                    quantity=executed_qty,
                    stop_price=stop_price,
                    position_side=position_side,
                    client_order_id=sl_coid,
                )
                if sl_order.error:
                    logger.error("[%s] Event SL placement failed under %s: %s", sym, current.mode, sl_order.error)
                    actions.append(f"{sym}:sl_failed")
                if state_writer:
                    state_writer.record_signal(SignalRecord(
                        timestamp=time.time(),
                        symbol=sym,
                        signal_type="EVENT_EXECUTOR",
                        side=position_side,
                        omega=0.0,
                        entry_price=entry_price,
                        action="executed",
                        reject_reason=f"event_entry:{current.mode}",
                    ))
                actions.append(f"{sym}:event_entry_{position_side}")
            except Exception as e:
                logger.error("[%s] Event entry failed under %s: %s", sym, current.mode, e)

    current.last_applied_at = time.time()
    current.status = "applied"
    current.message = ", ".join(actions) if actions else "no matching positions"
    _persist_event_state(write_control=True)
    return current

