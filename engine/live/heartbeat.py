"""Live system heartbeat loop."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

import dashboard.state as dash_state
from dashboard.state import AccountBalance, ExchangePosition, StateWriter, read_event_state
from engine.breadth_manager import BreadthManager
from engine.exception_tracker import EXCEPTION_LOG
from engine.global_risk_manager import CoinPosition, get_global_risk_manager
from engine.momentum_manager import MomentumManager, MomentumPoint, compute_symbol_momentum
from engine.order_reconcile import reconcile_stop_market_after_place_error, should_attempt_stop_reconcile
from engine.trader import Side
from exchange.binance_client import BinanceClient

from engine.run_env_snapshot import history_klines_limit
from engine.live.agent import V5TradingAgent
from engine.live.bootstrap import _append_jsonl, build_v5_trader, _get_strategy_paths_cached
from engine.live.constants import (
    DEFAULT_LEVERAGE,
    DEFAULT_SYMBOLS,
    LIVE_ENABLE_GRM,
    PURE_EXECUTOR_MODE,
    STRATEGY_PARITY_MODE,
    get_daily_loss_breaker_date,
    set_daily_loss_breaker_date,
)
from engine.live.event_state import apply_event_state
from engine.live.helpers import (
    _backfill_trade_history_from_exchange,
    _check_daily_loss_breaker,
    _ensure_entry_time,
    _maybe_trigger_position_reconcile_cooldown,
    _merge_live_position_into_state,
    abort_tentative_paper_ghost,
    mark_balance_sync_failed,
    should_abort_unconfirmed_desync,
    snapshot_reports_position_open,
)

logger = logging.getLogger(__name__)


def _refresh_fact_clock(
    state_writer: StateWriter,
    agents: dict[str, V5TradingAgent],
    heartbeat_seq: int,
) -> None:
    """Rewrite regime_live + handover without waiting for REST-heavy heartbeat I/O."""
    from engine.engine_handover import EngineHandoverManager
    from engine.regime_trace import maybe_emit_regime_trace

    _es = read_event_state()
    maybe_emit_regime_trace(
        state_writer=state_writer,
        active_symbols=list(agents.keys()),
        event_state_mode=str(getattr(_es, "mode", "") or ""),
        heartbeat_seq=int(heartbeat_seq or 0),
    )
    EngineHandoverManager.get().evaluate(ts=time.time())


async def v5_heartbeat_loop(
    agents: dict[str, V5TradingAgent],
    interval: float,
    state_writer: StateWriter,
    dry_run: bool = True,
    client: BinanceClient | None = None,
    private_api_enabled: bool = False,
) -> None:
    """Heartbeat for V5 system."""
    state_dir = Path(getattr(state_writer, "_dir", ""))
    strategy_paths = _get_strategy_paths_cached(state_dir)
    first_agent = next(iter(agents.values()), None)
    leverage = int(getattr(first_agent, "leverage", DEFAULT_LEVERAGE) or DEFAULT_LEVERAGE) if first_agent else int(DEFAULT_LEVERAGE)
    max_notional_usd = float(getattr(first_agent, "max_notional_usd", 0.0) or 0.0) if first_agent else 0.0
    risk_usd = float(getattr(first_agent, "risk_usd", 20.0) or 20.0) if first_agent else 20.0
    initial_balance_saved = bool(getattr(state_writer._state.balance, "initial_balance", 0) or 0)
    last_ticker_sync_ts = 0.0
    ticker_sync_interval_s = float(os.environ.get("TICKER_SYNC_INTERVAL_S", "30") or 30)
    cached_ticker_24h: dict[str, dict[str, float]] = {}
    last_account_sync_ts = 0.0
    account_sync_interval_s = float(os.environ.get("ACCOUNT_SYNC_INTERVAL_S", "30") or 30)
    cached_account_info: dict[str, Any] | None = None
    last_account_fresh_ok = False
    last_wallet_ledger_ts = 0.0
    try:
        wallet_ledger_interval_s = float(os.environ.get("WALLET_LEDGER_INTERVAL_S", "300") or 300)
    except Exception:
        wallet_ledger_interval_s = 300.0
    if wallet_ledger_interval_s < 60.0:
        wallet_ledger_interval_s = 60.0
    last_position_sync_ts = 0.0
    position_sync_interval_s = float(os.environ.get("POSITION_SYNC_INTERVAL_S", "30") or 30)
    cached_positions: dict[str, dict[str, Any] | None] = {}
    last_recovery_init_ts = 0.0
    kline_poll_task: asyncio.Task | None = None
    recovery_init_interval_s = 120.0
    recovery_init_batch_size = 2
    recovery_init_pace_s = 0.5
    last_positions_bulk_sync_ts = 0.0
    last_event_signature = ""
    # Defer first periodic backfill so heartbeat can adopt exchange positions immediately.
    # A 23-symbol / 7-day backfill on the first tick previously blocked the loop for hours.
    last_periodic_backfill_ts = time.time()
    periodic_backfill_interval_s = float(os.environ.get("EXCHANGE_BACKFILL_INTERVAL_S", "120") or 120)
    try:
        periodic_backfill_timeout_s = float(os.environ.get("EXCHANGE_BACKFILL_TIMEOUT_S", "45") or 45)
    except Exception:
        periodic_backfill_timeout_s = 45.0
    if periodic_backfill_timeout_s <= 0:
        periodic_backfill_timeout_s = 45.0
    last_cn_momentum_dump_midnight_ms = 0
    last_cn_breadth_dump_ts = 0.0

    try:
        fact_clock_s = float(os.environ.get("V5_FACT_CLOCK_SEC", "8") or 8)
    except Exception:
        fact_clock_s = 8.0
    # Dashboard "在线" requires state.json age <= 15s. Keep this strictly below that.
    fact_clock_s = min(12.0, max(4.0, fact_clock_s))

    async def _fact_clock_loop() -> None:
        while True:
            try:
                seq = int(getattr(v5_heartbeat_loop, "_heartbeat_count", 0) or 0)
                _refresh_fact_clock(state_writer, agents, seq)
                try:
                    # Heartbeat REST (coverage/account/algo) often exceeds 15s.
                    # Touch last_update so the dashboard does not flip to 延迟.
                    state_writer.flush()
                except Exception as _e_flush:
                    EXCEPTION_LOG.record("main.fact_clock_flush", _e_flush)
                await asyncio.sleep(fact_clock_s)
            except asyncio.CancelledError:
                raise
            except Exception as _e_fc:
                EXCEPTION_LOG.record("main.fact_clock_loop", _e_fc)
                await asyncio.sleep(fact_clock_s)

    fact_task = asyncio.create_task(_fact_clock_loop(), name="v5_fact_clock")
    while True:
        try:
            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            logger.warning("Heartbeat cancelled, exiting...")
            fact_task.cancel()
            break
        try:
            logger.info("-" * 40)
            logger.info("V5 HEARTBEAT @ %s UTC", time.strftime("%H:%M:%S", time.gmtime()))

            if not hasattr(v5_heartbeat_loop, "_heartbeat_count"):
                v5_heartbeat_loop._heartbeat_count = 0
            v5_heartbeat_loop._heartbeat_count += 1
            # Refresh fact files before REST I/O. A 3–6 minute ticker/algo
            # stall must not expire regime_live.json and lock every new open.
            try:
                _refresh_fact_clock(
                    state_writer, agents, int(v5_heartbeat_loop._heartbeat_count),
                )
            except Exception as _e_facts:
                EXCEPTION_LOG.record("main.heartbeat_fact_clock", _e_facts)
            try:
                from engine.live.disk_gc import maybe_run_disk_gc

                await asyncio.to_thread(maybe_run_disk_gc, Path(getattr(state_writer, "_dir", "") or state_dir))
            except Exception as _e_gc:
                EXCEPTION_LOG.record("main.heartbeat_disk_gc", _e_gc)
            if v5_heartbeat_loop._heartbeat_count % 6 == 0:
                for agent in agents.values():
                    if hasattr(agent.trader, "_desync_fix_count"):
                        agent.trader._desync_fix_count.clear()

            # ─── Daily loss breaker: CST day reset + heartbeat enforce ───
            from datetime import datetime as _dt_hb, timedelta as _td_hb, timezone as _tz_hb
            _cst = _tz_hb(_td_hb(hours=8))
            _today_hb = _dt_hb.now(_cst).strftime("%Y-%m-%d")
            _latched_day = get_daily_loss_breaker_date()
            if _latched_day and _latched_day != _today_hb:
                logger.info("[CIRCUIT_BREAKER] New CST day — resetting daily loss breaker.")
                set_daily_loss_breaker_date("")
                try:
                    from dashboard.state import write_event_state
                    _es = read_event_state()
                    if _es.mode == "REDUCE_ONLY" and "DailyLossBreaker" in str(_es.reason or ""):
                        _es.mode = "NORMAL"
                        _es.reason = "DailyLossBreaker:auto_reset"
                        _es.requested_by = "circuit_breaker"
                        _es.updated_at = time.time()
                        write_event_state(_es)
                        logger.info("[CIRCUIT_BREAKER] Restored event_state to NORMAL.")
                except Exception as _e_cb:
                    logger.warning("[CIRCUIT_BREAKER] Failed to reset event_state: %s", _e_cb)
            try:
                _tripped, _dpct = _check_daily_loss_breaker(state_writer)
                if _tripped and v5_heartbeat_loop._heartbeat_count % 6 == 1:
                    logger.warning("[CIRCUIT_BREAKER] active daily_pnl_pct=%.2f REDUCE_ONLY", _dpct)
            except Exception as _e_dl:
                EXCEPTION_LOG.record("main.heartbeat_daily_loss_breaker", _e_dl)
            # ─── End daily loss breaker ───

            try:
                from engine.live.risk_guards import (
                    apply_kill_switch_event_state,
                    evaluate_kill_switch,
                )

                ks_stop, ks_reason = evaluate_kill_switch(
                    state_writer=state_writer,
                    state_dir=Path(state_writer._dir),
                )
                if ks_stop:
                    apply_kill_switch_event_state(
                        state_dir=Path(state_writer._dir),
                        reason=ks_reason,
                    )
                    if v5_heartbeat_loop._heartbeat_count % 6 == 1:
                        logger.warning("[KILL_SWITCH] active: %s", ks_reason)
            except Exception as _e_ks:
                EXCEPTION_LOG.record("main.heartbeat_kill_switch", _e_ks)

            now_ts = time.time()
            if client and private_api_enabled:
                try:
                    await client.maybe_resync_time()
                except Exception as _e_ts:
                    logger.debug("[TimeSync] periodic resync skipped: %s", _e_ts)
            try:
                io_timeout_s = float(os.environ.get("V5_IO_TIMEOUT_SEC", "12") or 12)
            except Exception:
                io_timeout_s = 12.0
            if io_timeout_s <= 0:
                io_timeout_s = 12.0

            async def _call(tag: str, coro: Any, timeout_s: float | None = None) -> Any:
                t = float(timeout_s if timeout_s is not None else io_timeout_s)
                try:
                    return await asyncio.wait_for(coro, timeout=t)
                except asyncio.TimeoutError:
                    logger.warning("  [%s] timeout: %.1fs", tag, t)
                    return None
                except Exception as e:
                    logger.warning("  [%s] failed: %s", tag, e)
                    return None
            _es0 = read_event_state()
            try:
                from dashboard.state import write_event_state
                if (
                    _es0.mode == "REDUCE_ONLY"
                    and str(_es0.requested_by or "") == "sync_cooldown"
                    and float(getattr(_es0, "auto_cooldown_until", 0.0) or 0.0) > 0.0
                    and now_ts >= float(getattr(_es0, "auto_cooldown_until", 0.0) or 0.0)
                ):
                    _es0.mode = "NORMAL"
                    _es0.reason = "SyncCooldown:auto_reset"
                    _es0.auto_cooldown_until = 0.0
                    _es0.updated_at = now_ts
                    write_event_state(_es0)
                    logger.info("[SYNC_COOLDOWN] Restored event_state to NORMAL.")
                if (
                    _es0.mode == "REDUCE_ONLY"
                    and str(_es0.requested_by or "") == "position_reconcile"
                    and float(getattr(_es0, "auto_cooldown_until", 0.0) or 0.0) > 0.0
                    and now_ts >= float(getattr(_es0, "auto_cooldown_until", 0.0) or 0.0)
                ):
                    _es0.mode = "NORMAL"
                    _es0.reason = "PositionReconcile:auto_reset"
                    _es0.auto_cooldown_until = 0.0
                    _es0.updated_at = now_ts
                    write_event_state(_es0)
                    logger.info("[POSITION_RECONCILE] Restored event_state to NORMAL.")
            except Exception as _e_sc:
                logger.debug("[SYNC_COOLDOWN] auto-reset check failed: %s", _e_sc)
            trade_totals: dict[str, int] = {}
            trade_wins: dict[str, int] = {}
            for t in list(getattr(state_writer._state, "trades", []) or []):
                sym = str(getattr(t, "symbol", "") or "")
                if not sym:
                    continue
                trade_totals[sym] = trade_totals.get(sym, 0) + 1
                if str(getattr(t, "outcome", "") or "").lower() == "tp":
                    trade_wins[sym] = trade_wins.get(sym, 0) + 1
            event_state = _es0
            event_signature = f"{event_state.mode}|{event_state.updated_at:.3f}|{event_state.reason}"
            if event_signature != last_event_signature:
                logger.warning(
                    "[Event] mode=%s by=%s reason=%s status=%s",
                    event_state.mode,
                    event_state.requested_by or "system",
                    event_state.reason or "—",
                    event_state.status,
                )
                last_event_signature = event_signature
            event_state = await apply_event_state(event_state, agents, state_writer, client, dry_run)
            state_writer._state.event_state = event_state

            if client and not dry_run:
                try:
                    from engine.hermes_async import poll as _hermes_async_poll
                    from engine.hermes_entry_audit import append_entry_llm_result
                except Exception:
                    _hermes_async_poll = None
                    append_entry_llm_result = None
                if _hermes_async_poll is not None:
                    for _sym, _agent in list(agents.items()):
                        aid = str(getattr(_agent, "_entry_audit_async_id", "") or "").strip()
                        if not aid:
                            continue
                        rr = _hermes_async_poll(aid)
                        if not isinstance(rr, dict):
                            continue
                        try:
                            if append_entry_llm_result is not None:
                                append_entry_llm_result(
                                    audit_id=aid,
                                    llm_result=rr,
                                    applied_ts=float(now_ts),
                                    coin=str(getattr(_agent, "trader", None).coin if getattr(_agent, "trader", None) else _sym),
                                    side=str(getattr(_agent, "_entry_audit_async_side", "") or ""),
                                )
                        except Exception as _e:
                            EXCEPTION_LOG.record("main.heartbeat_hermes_entry_poll", _e)
                        _agent._entry_audit_async_id = ""
                        if not rr.get("ok"):
                            continue
                        try:
                            obj = json.loads(str(rr.get("content") or "{}"))
                        except Exception:
                            obj = {}
                        try:
                            score = float(obj.get("score") or 0.0)
                        except Exception:
                            score = 0.0
                        category = str(obj.get("category") or "UNKNOWN").strip().upper()
                        reason = str(obj.get("reason") or "").strip()
                        exit_score = float(os.environ.get("V5_HERMES_ENTRY_AUDIT_EXIT_SCORE", "30") or 30.0)
                        must_exit = bool(score <= exit_score)
                        if (not must_exit) and category == "COUNTER_TREND":
                            omega0 = float(getattr(_agent, "_entry_audit_async_omega", 0.0) or 0.0)
                            rr0 = str(reason or "")
                            if ("BTC_PRESSURE" in rr0 or "SYMBOL_PRESSURE" in rr0) and (omega0 > 0 and omega0 <= 1.4):
                                must_exit = True
                        if not must_exit:
                            continue
                        try:
                            _agent._record_execution_event(
                                stage="close",
                                event="ENTRY_AUDIT_ASYNC_EXIT",
                                side=str(getattr(_agent, "_entry_audit_async_side", "") or ""),
                                reason=f"{category}|score={score:.1f}|{str(reason)[:180]}",
                                client_order_id=str(_agent._make_client_order_id("C")),
                                order_id=0,
                                position_lifecycle_id=str(getattr(_agent, "_entry_audit_async_pos_id", "") or ""),
                            )
                        except Exception as _e:
                            EXCEPTION_LOG.record("main.heartbeat_hermes_entry_reject", _e)
                        try:
                            from engine.live.exec_safety import flatten_if_exchange_flat

                            _sent = await _agent._guarded_close(
                                side=str(getattr(_agent, "_entry_audit_async_side", "") or ""),
                                reason=f"ENTRY_AUDIT_ASYNC_EXIT:{category}",
                                coid=_agent._make_client_order_id("C"),
                            )
                            if _sent.sent:
                                _flat, _fwhy = await flatten_if_exchange_flat(client, _agent, _sym)
                                if not _flat:
                                    logger.warning("[%s] Async entry audit close not yet flat: %s", _sym, _fwhy)
                            else:
                                logger.error("[%s] Async entry audit close not sent: %s %s", _sym, _sent.status, _sent.why)
                        except Exception as _ce:
                            logger.error("[%s] Async entry audit close failed: %s", _sym, _ce)
                        try:
                            state_writer.flush()
                        except Exception as _e:
                            EXCEPTION_LOG.record("main.heartbeat_hermes_entry_flush", _e)
                        break

            if (
                client
                and not dry_run
                and (now_ts - last_periodic_backfill_ts) >= periodic_backfill_interval_s
            ):
                try:
                    lookback_sec = float(os.environ.get("TRADE_HISTORY_LOOKBACK_SEC", str(86400 * 7)) or (86400 * 7))
                    start_ts = max(float(state_writer._state.system_start_time or 0.0), now_ts - lookback_sec)
                    backfill_symbols = list(agents.keys())  # 回填全部币种
                    backfilled = await asyncio.wait_for(
                        _backfill_trade_history_from_exchange(
                            state_writer,
                            client,
                            backfill_symbols,
                            start_ts,
                        ),
                        timeout=float(periodic_backfill_timeout_s),
                    )
                    if backfilled > 0:
                        state_writer.flush()
                    last_periodic_backfill_ts = now_ts
                except asyncio.TimeoutError:
                    logger.warning(
                        "Exchange trade backfill timed out after %.0fs (periodic); continuing heartbeat",
                        float(periodic_backfill_timeout_s),
                    )
                    last_periodic_backfill_ts = now_ts
                except Exception as e:
                    logger.warning("Exchange trade backfill failed (periodic): %s", e)
                    last_periodic_backfill_ts = now_ts

            ticker_24h: dict[str, dict[str, float]] = cached_ticker_24h
            if client:
                try:
                    if not cached_ticker_24h or now_ts - last_ticker_sync_ts >= ticker_sync_interval_s:
                        try:
                            tmo = float(os.environ.get("TICKER24H_TIMEOUT_S", "8") or 8)
                        except Exception:
                            tmo = 8.0
                        resp = await _call("Ticker24h", client.get_24hr_tickers(DEFAULT_SYMBOLS), timeout_s=tmo)
                        if isinstance(resp, dict):
                            cached_ticker_24h = resp
                            try:
                                from engine.orthogonal.runtime import cache_ticker_24h, get_runtime
                                from engine.orthogonal.directional_guard import tick_from_runtime
                                n24 = cache_ticker_24h(resp)
                                if n24 > 0:
                                    tick_from_runtime(get_runtime())
                            except Exception as _te:
                                EXCEPTION_LOG.record("main.heartbeat_p0_ticker24h", _te)
                        last_ticker_sync_ts = now_ts
                    ticker_24h = cached_ticker_24h
                except Exception as e:
                    logger.warning("  [Ticker24h] Sync failed: %s", e)

            try:
                cn_tz = timezone(timedelta(hours=8))
                cn_now = datetime.fromtimestamp(float(now_ts), tz=cn_tz)
                cn_midnight = cn_now.replace(hour=0, minute=0, second=0, microsecond=0)
                cn_midnight_ms = int(cn_midnight.timestamp() * 1000)
                change_pct: dict[str, float] = {}
                momentum_symbols = {}
                for sym, agent0 in agents.items():
                    sym_u = str(sym).upper()
                    try:
                        cur_px = float(ticker_24h.get(sym_u, {}).get("lastPrice", 0.0) or 0.0)
                        if cur_px <= 0:
                            cur_px = float(getattr(getattr(agent0, "state", None), "last_price", 0.0) or 0.0)
                        bars1h = agent0.trader.get_trend_bars_1h() if getattr(agent0, "trader", None) else []
                        pts1h = [
                            MomentumPoint(
                                ts_ms=int(getattr(b, "timestamp_ms", 0) or 0),
                                close=float(getattr(b, "close", 0.0) or 0.0),
                            )
                            for b in bars1h
                        ]
                        sm = compute_symbol_momentum(symbol=sym_u, points_1h=pts1h, ref_midnight_ms=int(cn_midnight_ms))
                        if sm is not None:
                            momentum_symbols[sym_u] = sm
                        from engine.cn_session_breadth import cn_session_ref_open, session_change_pct
                        bars3m = list(getattr(getattr(agent0, "trader", None), "_trend_3m_bucket", []) or [])
                        ref_open = cn_session_ref_open(
                            bars1h, bars_3m=bars3m, midnight_ms=int(cn_midnight_ms),
                        )
                        pct = session_change_pct(cur_px, ref_open)
                        if pct is not None:
                            change_pct[sym_u] = float(pct)
                    except Exception:
                        continue
                BreadthManager.get_instance().update(
                    ts=float(now_ts),
                    ref_midnight_ms=int(cn_midnight_ms),
                    change_pct=change_pct,
                    date_cn=cn_midnight.strftime("%Y-%m-%d"),
                )
                try:
                    from engine.book_spine import BookSpineManager
                    BookSpineManager.get().evaluate(ts=float(now_ts))
                except Exception as _be:
                    EXCEPTION_LOG.record("main.heartbeat_book_spine", _be)
                try:
                    from engine.btc_shock_reversal import BtcShockReversalManager, merge_live_quotes
                    agent_px: dict[str, float] = {}
                    for row_sym, ag in (agents or {}).items():
                        try:
                            px = float(getattr(getattr(ag, "state", None), "last_price", 0.0) or 0.0)
                        except (TypeError, ValueError):
                            px = 0.0
                        if px > 0:
                            agent_px[str(row_sym).upper()] = px
                    quotes, weights = merge_live_quotes(ticker_24h, agent_px)
                    if quotes:
                        shock_mgr = BtcShockReversalManager.get()
                        shock_mgr.feed_quotes(quotes, ts=float(now_ts), weights=weights)
                        shock_mgr.evaluate(ts=float(now_ts))
                        from engine.btc_reversal import BtcReversalManager
                        rev_mgr = BtcReversalManager.get()
                        rev_mgr.feed_quotes(quotes, ts=float(now_ts), weights=weights)
                        rev_mgr.evaluate(ts=float(now_ts))
                except Exception as _se:
                    EXCEPTION_LOG.record("main.heartbeat_btc_shock", _se)
                try:
                    from engine.engine_handover import EngineHandoverManager
                    EngineHandoverManager.get().evaluate(ts=float(now_ts))
                except Exception as _he:
                    EXCEPTION_LOG.record("main.heartbeat_engine_handover", _he)
                MomentumManager.get_instance().update(ts=float(now_ts), ref_midnight_ms=int(cn_midnight_ms), symbols=momentum_symbols)
                if now_ts - float(last_cn_breadth_dump_ts or 0.0) >= 10.0:
                    try:
                        p = Path(state_writer._dir) / "cn_session_breadth.json"
                        tmp = p.with_suffix(".json.tmp")
                        obj = BreadthManager.get_instance().to_dict()
                        obj["date_cn"] = cn_midnight.strftime("%Y-%m-%d")
                        with open(tmp, "w", encoding="utf-8") as f:
                            json.dump(obj, f, ensure_ascii=False, indent=2)
                        tmp.replace(p)
                        last_cn_breadth_dump_ts = float(now_ts)
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.heartbeat_cn_breadth", _e)
                    try:
                        from engine.btc_shock_reversal import BtcShockReversalManager
                        p = Path(state_writer._dir) / "btc_shock_reversal.json"
                        tmp = p.with_suffix(".json.tmp")
                        obj = BtcShockReversalManager.get().snapshot().to_dict()
                        obj["name"] = "BTC_SHOCK_REVERSAL"
                        with open(tmp, "w", encoding="utf-8") as f:
                            json.dump(obj, f, ensure_ascii=False, indent=2)
                        tmp.replace(p)
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.heartbeat_btc_shock_dump", _e)
                    try:
                        from engine.book_spine import BookSpineManager
                        p = Path(state_writer._dir) / "book_spine.json"
                        tmp = p.with_suffix(".json.tmp")
                        obj = BookSpineManager.get().snapshot().to_dict()
                        with open(tmp, "w", encoding="utf-8") as f:
                            json.dump(obj, f, ensure_ascii=False, indent=2)
                        tmp.replace(p)
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.heartbeat_book_spine_dump", _e)
                    try:
                        from engine.btc_reversal import BtcReversalManager
                        p = Path(state_writer._dir) / "btc_reversal.json"
                        tmp = p.with_suffix(".json.tmp")
                        obj = BtcReversalManager.get().snapshot().to_dict()
                        with open(tmp, "w", encoding="utf-8") as f:
                            json.dump(obj, f, ensure_ascii=False, indent=2)
                        tmp.replace(p)
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.heartbeat_btc_reversal_dump", _e)
                    try:
                        from engine.engine_handover import EngineHandoverManager
                        p = Path(state_writer._dir) / "engine_handover.json"
                        tmp = p.with_suffix(".json.tmp")
                        obj = EngineHandoverManager.get().snapshot().to_dict()
                        with open(tmp, "w", encoding="utf-8") as f:
                            json.dump(obj, f, ensure_ascii=False, indent=2)
                        tmp.replace(p)
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.heartbeat_engine_handover_dump", _e)
                    try:
                        from engine.orthogonal.directional_guard import (
                            first_screen_lines,
                            last_directional_guard,
                        )
                        p = Path(state_writer._dir) / "p0_directional_guard.json"
                        tmp = p.with_suffix(".json.tmp")
                        snap = last_directional_guard()
                        obj = snap.to_dict()
                        obj["name"] = "P0_DIRECTIONAL_DEFENSE_GUARD"
                        obj["first_screen_lines"] = first_screen_lines(snap)
                        with open(tmp, "w", encoding="utf-8") as f:
                            json.dump(obj, f, ensure_ascii=False, indent=2)
                        tmp.replace(p)
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.heartbeat_p0_guard_dump", _e)
                    try:
                        from engine.orthogonal.runtime import last_portfolio_decision
                        from engine.position_continuity.portfolio_mode_clock import (
                            build_tick_from_portfolio_decision,
                            get_portfolio_mode_clock,
                        )

                        _pdec = last_portfolio_decision()
                        _ptick = build_tick_from_portfolio_decision(_pdec)
                        _pclk = get_portfolio_mode_clock()
                        _pclk.load_once(state_writer._dir)
                        _pclk.observe_regime(
                            direction=_ptick.trend_direction,
                            phase=_ptick.phase,
                            data_quality=_ptick.data_quality,
                            trend_valid_now=_ptick.trend_valid,
                            wall_ms=int(float(now_ts) * 1000.0),
                        )
                        _pclk.heartbeat_write(state_dir=state_writer._dir)
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.heartbeat_portfolio_mode_shadow", _e)
                    try:
                        from engine.orthogonal.directional_guard import last_directional_guard
                        from engine.orthogonal.judgment_router import (
                            JudgmentRouter,
                            append_disagreement,
                            disagreement_with_p0,
                            router_enabled,
                            tick_from_guard,
                        )
                        if router_enabled():
                            now_ms = int(float(now_ts) * 1000.0)
                            state_dir = Path(state_writer._dir)
                            JudgmentRouter.get().restore_from_dir(state_dir, now_ms=now_ms)
                            js = tick_from_guard(as_of_ms=now_ms)
                            dj = disagreement_with_p0(js, last_directional_guard())
                            p = state_dir / "judgment_router_j1.json"
                            tmp = p.with_suffix(".json.tmp")
                            obj = JudgmentRouter.get().dump_dict()
                            obj["p0_j1_disagreement"] = dj
                            with open(tmp, "w", encoding="utf-8") as f:
                                json.dump(obj, f, ensure_ascii=False, indent=2)
                            tmp.replace(p)
                            append_disagreement(state_dir, dj, as_of_ms=js.as_of_ms)
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.heartbeat_j1_dump", _e)
                if int(cn_midnight_ms) != int(last_cn_momentum_dump_midnight_ms) and momentum_symbols:
                    try:
                        p = Path(state_writer._dir) / "market_momentum_cn0.json"
                        tmp = p.with_suffix(".json.tmp")
                        obj = {
                            "ts": float(now_ts),
                            "ref_midnight_ms": int(cn_midnight_ms),
                            "date_cn": cn_midnight.strftime("%Y-%m-%d"),
                            "symbols": {k: v.__dict__ for k, v in momentum_symbols.items()},
                        }
                        with open(tmp, "w", encoding="utf-8") as f:
                            json.dump(obj, f, ensure_ascii=False, indent=2)
                        tmp.replace(p)
                        last_cn_momentum_dump_midnight_ms = int(cn_midnight_ms)
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.heartbeat_cn_momentum", _e)
            except Exception as _e:
                EXCEPTION_LOG.record("main.heartbeat_ticker_24h", _e)

            poll_enabled = str(os.environ.get("WS_POLL_FALLBACK", "1") or "1").strip().lower() in {"1", "true", "yes", "y", "on"}
            feed_mode = str(os.environ.get("V5_LIVE_FEED_MODE", "auto") or "auto").strip().lower()
            if feed_mode in {"rest", "poll", "rest_poll"}:
                # Orchestrator already owns the REST kline poller. Extra aiohttp
                # fallback here saturates SSL (FORCE_CLOSE) and blocks set_leverage.
                poll_enabled = False
            ws_stale_sec = float(os.environ.get("WS_STALE_SEC", "600") or 600)
            ws_closed_bar_stale_sec = float(os.environ.get("WS_CLOSED_BAR_STALE_SEC", "480") or 480)
            poll_interval_sec = float(os.environ.get("WS_POLL_INTERVAL_SEC", "45") or 45)
            poll_limit = int(float(os.environ.get("WS_POLL_LIMIT", "5") or 5))
            if client and poll_enabled:
                now_ms = int(now_ts * 1000)
                try:
                    poll_concurrency = int(float(os.environ.get("WS_POLL_CONCURRENCY", "2") or 2))
                except Exception:
                    poll_concurrency = 2
                try:
                    poll_max_symbols = int(float(os.environ.get("WS_POLL_MAX_SYMBOLS", "6") or 6))
                except Exception:
                    poll_max_symbols = 6
                if poll_concurrency <= 0:
                    poll_concurrency = 1
                if poll_max_symbols <= 0:
                    poll_max_symbols = 0

                open_syms_hint: set[str] = set()
                try:
                    for sym0, p0 in (cached_positions or {}).items():
                        if not p0:
                            continue
                        try:
                            amt0 = float(p0.get("positionAmt", 0) or 0.0)
                        except Exception:
                            amt0 = 0.0
                        if abs(amt0) > 1e-12:
                            open_syms_hint.add(str(sym0).upper().strip())
                except Exception:
                    open_syms_hint = set()

                candidates: list[tuple[int, float, str, Any, int]] = []
                for sym, agent in agents.items():
                    last_poll = float(getattr(agent, "_last_fallback_poll_ts", 0.0) or 0.0)
                    if now_ts - last_poll < poll_interval_sec:
                        continue
                    ws_last = float(getattr(agent, "_ws_last_msg_ts", 0.0) or 0.0)
                    last_closed_close_ms = int(getattr(agent, "_ws_last_closed_close_time_ms", 0) or 0)
                    ws_fresh = bool(ws_last > 0 and (now_ts - ws_last) < ws_stale_sec)
                    closed_bar_fresh = bool(
                        last_closed_close_ms > 0
                        and (now_ms - last_closed_close_ms) < int(ws_closed_bar_stale_sec * 1000)
                    )
                    # WS still delivering ticks => skip REST poll even if closed bar is slightly late.
                    if ws_fresh:
                        continue
                    if (not ws_fresh) and closed_bar_fresh and ws_last <= 0:
                        continue
                    last_ms = int(getattr(agent, "_last_closed_kline_start_ms", 0) or 0)
                    prio = 1
                    try:
                        if bool(getattr(getattr(agent, "state", None), "position_open", False)):
                            prio = 2
                    except Exception:
                        prio = 1
                    if str(sym).upper().strip() in open_syms_hint:
                        prio = 2
                    candidates.append((int(prio), float(last_poll), str(sym), agent, int(last_ms)))

                if candidates:
                    candidates.sort(key=lambda x: (-x[0], x[1], x[2]))
                pending: list[tuple[str, Any, int]] = [(sym, agent, last_ms) for _, _, sym, agent, last_ms in candidates]
                if poll_max_symbols > 0 and len(pending) > poll_max_symbols:
                    pending = pending[:poll_max_symbols]
                for _sym, _agent, _ in pending:
                    try:
                        _agent._last_fallback_poll_ts = now_ts
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.heartbeat_fallback_poll", _e)

                if pending:
                    sem = asyncio.Semaphore(int(poll_concurrency))
                    polled = 0
                    delivered = 0
                    failed = 0

                    async def _poll_one(sym: str, agent: Any, last_ms: int) -> None:
                        nonlocal polled, delivered, failed
                        async with sem:
                            try:
                                try:
                                    tmo = float(os.environ.get("WS_POLL_KLINES_TIMEOUT_S", "8") or 8)
                                except Exception:
                                    tmo = 8.0
                                klines = await _call(f"KlinesPoll:{sym}", client.get_klines(sym, interval="3m", limit=poll_limit), timeout_s=tmo)
                                if not isinstance(klines, list):
                                    failed += 1
                                    return
                                closed_new = [
                                    k for k in klines
                                    if int(k.get("timestamp", 0) or 0) > last_ms
                                    and int(k.get("close_time", 0) or 0) <= (now_ms - 1000)
                                ]
                                polled += 1
                                if closed_new:
                                    delivered += len(closed_new)
                                for k in closed_new:
                                    try:
                                        ct = int(k.get("close_time", 0) or 0)
                                    except Exception:
                                        ct = 0
                                    bar = {
                                        "timestamp": int(k.get("timestamp", 0) or 0),
                                        "close_time": int(ct),
                                        "open": float(k.get("open", 0) or 0),
                                        "high": float(k.get("high", 0) or 0),
                                        "low": float(k.get("low", 0) or 0),
                                        "close": float(k.get("close", 0) or 0),
                                        "volume": float(k.get("volume", 0) or 0),
                                        "is_closed": True,
                                    }
                                    await agent.on_kline(sym, bar)
                                    try:
                                        agent._ws_last_msg_ts = float(time.time())
                                        if ct > 0:
                                            agent._ws_last_closed_close_time_ms = int(ct)
                                        agent._last_closed_kline_start_ms = int(bar.get("timestamp", 0) or 0)
                                    except Exception as _e:
                                        EXCEPTION_LOG.record("main.heartbeat_fallback_agent_ms", _e)
                            except Exception:
                                failed += 1

                    async def _run_kline_poll_bg(poll_tasks: list[asyncio.Task]) -> None:
                        await asyncio.gather(*poll_tasks, return_exceptions=True)
                        if failed > 0:
                            logger.warning(
                                "[WS Fallback] polled=%d symbols=%d delivered=%d failed=%d (ws_stale=%ds closed_bar_stale=%ds)",
                                polled,
                                len(pending),
                                delivered,
                                failed,
                                int(ws_stale_sec),
                                int(ws_closed_bar_stale_sec),
                            )
                        elif delivered > 0:
                            logger.info(
                                "[WS Fallback] recovered %d bar(s) for %d symbol(s)",
                                delivered,
                                len(pending),
                            )

                    if kline_poll_task is not None and not kline_poll_task.done():
                        logger.info("[WS Fallback] kline poll still running — not blocking heartbeat")
                    else:
                        tasks = [asyncio.create_task(_poll_one(sym, agent, last_ms)) for sym, agent, last_ms in pending]
                        kline_poll_task = asyncio.create_task(_run_kline_poll_bg(tasks))

            fresh_account_positions = None
            if client and private_api_enabled:
                try:
                    if cached_account_info is None or now_ts - last_account_sync_ts >= account_sync_interval_s:
                        try:
                            tmo = float(os.environ.get("ACCOUNT_TIMEOUT_S", "20") or 20)
                        except Exception:
                            tmo = 20.0
                        tmo = max(8.0, float(tmo))
                        book_unknown_acct = False
                        try:
                            from engine.live.position_caps import positions_book_unknown as _pbu
                            book_unknown_acct = bool(_pbu(state_writer))
                        except Exception:
                            book_unknown_acct = True
                        if book_unknown_acct:
                            # UNKNOWN book must recover via /account positions[], not shorter timeouts.
                            try:
                                tmo = max(
                                    tmo,
                                    float(os.environ.get("ACCOUNT_TIMEOUT_WHEN_BOOK_UNKNOWN_S", "25") or 25),
                                )
                            except Exception:
                                tmo = max(tmo, 25.0)
                        info = await _call("Account", client.get_account_info(), timeout_s=tmo)
                        if (not isinstance(info, dict) or (not info)) and (not book_unknown_acct):
                            # One retry — Account often loses the race to kline/order polls.
                            retry_tmo = max(tmo, float(os.environ.get("ACCOUNT_RETRY_TIMEOUT_S", "25") or 25))
                            await asyncio.sleep(0.35)
                            info = await _call("AccountRetry", client.get_account_info(), timeout_s=retry_tmo)
                        if not isinstance(info, dict) or (not info):
                            if isinstance(cached_account_info, dict) and cached_account_info:
                                logger.warning(
                                    "  [Balance] Account timeout — publishing cached account_info (stale mark)"
                                )
                                # Keep serving last good payload; mark sync jitter for UI.
                                account_info = cached_account_info
                                wallet_balance = float(account_info.get("totalWalletBalance", 0)) or 0
                                total_balance = wallet_balance
                                state_writer._state.balance = AccountBalance(
                                    total_balance=total_balance,
                                    available_balance=float(account_info.get("availableBalance", 0)),
                                    margin_used=float(account_info.get("totalInitialMargin", 0)),
                                    unrealized_pnl=float(account_info.get("totalUnrealizedProfit", 0)),
                                    margin_ratio=float(account_info.get("totalMaintMargin", 0))
                                    / float(account_info.get("totalMarginBalance", 1) or 1),
                                    initial_balance=state_writer._state.balance.initial_balance,
                                    timestamp=time.time(),
                                    sync_ok=False,
                                    sync_error="account_info_timeout_using_cache",
                                )
                                # Back off a bit so we don't stampede Account while REST is hot.
                                last_account_sync_ts = now_ts
                                last_account_fresh_ok = False
                                raise RuntimeError("account_info_timeout_using_cache")
                            raise RuntimeError("account_info_unavailable")
                        cached_account_info = info
                        last_account_sync_ts = now_ts
                        last_account_fresh_ok = True
                        try:
                            from engine.live.position_caps import positions_from_account_info
                            fresh_account_positions = positions_from_account_info(info)
                        except Exception:
                            fresh_account_positions = None
                    elif last_account_fresh_ok:
                        try:
                            from engine.live.position_caps import positions_from_account_info
                            fresh_account_positions = positions_from_account_info(cached_account_info)
                        except Exception:
                            fresh_account_positions = None
                    account_info = cached_account_info or {}
                    try:
                        from engine.position_continuity.hard_event_shadow import tick_hard_event_shadow

                        tick_hard_event_shadow(
                            state_writer=state_writer,
                            now_ts=float(now_ts),
                            account_info=account_info if isinstance(account_info, dict) else {},
                        )
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.heartbeat_hard_event_shadow_acct", _e)
                    wallet_balance = float(account_info.get("totalWalletBalance", 0)) or 0
                    total_balance = wallet_balance  # Use wallet balance for display
                    ini_prev = float(getattr(state_writer._state.balance, "initial_balance", 0.0) or 0.0)
                    try:
                        from engine.live.perf_epoch import epoch_initial_balance, load_perf_epoch

                        _ep = load_perf_epoch(state_dir)
                        _ep_ini = epoch_initial_balance(_ep)
                        if _ep_ini > 0:
                            state_writer._state.balance.initial_balance = float(_ep_ini)
                            initial_balance_saved = True
                    except Exception:
                        pass
                    if not initial_balance_saved:
                        state_writer._state.balance.initial_balance = total_balance
                        initial_balance_saved = True
                        logger.info("  [Balance] Initial balance saved: $%.2f", total_balance)
                    elif total_balance > 0 and ini_prev > 0 and total_balance > ini_prev * 1.8:
                        # Stale baseline from old small account — anchor to today's open wallet once.
                        try:
                            from datetime import datetime as _dt_b, timedelta as _td_b, timezone as _tz_b

                            _cst_b = _tz_b(_td_b(hours=8))
                            day0 = _dt_b.now(_cst_b).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
                            snap_path = Path(state_dir) / "equity_snapshots.jsonl"
                            w0 = 0.0
                            if snap_path.exists():
                                for _line in snap_path.read_text(encoding="utf-8").splitlines():
                                    try:
                                        _o = json.loads(_line)
                                    except Exception:
                                        continue
                                    _ts = float(_o.get("ts") or 0.0)
                                    if _ts >= day0:
                                        w0 = float(_o.get("wallet") or 0.0)
                                        break
                            if w0 > 0 and abs(w0 - total_balance) / max(total_balance, 1.0) < 0.4:
                                state_writer._state.balance.initial_balance = w0
                                logger.info(
                                    "  [Balance] Repaired stale initial_balance %.2f -> day-open %.2f",
                                    ini_prev,
                                    w0,
                                )
                        except Exception as _e_ib:
                            EXCEPTION_LOG.record("main.heartbeat_repair_initial_balance", _e_ib)
                    state_writer._state.balance = AccountBalance(
                        total_balance=total_balance,
                        available_balance=float(account_info.get("availableBalance", 0)),
                        margin_used=float(account_info.get("totalInitialMargin", 0)),
                        unrealized_pnl=float(account_info.get("totalUnrealizedProfit", 0)),
                        margin_ratio=float(account_info.get("totalMaintMargin", 0))
                        / float(account_info.get("totalMarginBalance", 1) or 1),
                        initial_balance=state_writer._state.balance.initial_balance,
                        timestamp=time.time(),
                        sync_ok=True,
                        sync_error="",
                    )
                    try:
                        equity = float(state_writer._state.balance.total_balance) + float(state_writer._state.balance.unrealized_pnl)
                        _append_jsonl(
                            Path(state_dir) / "equity_snapshots.jsonl",
                            {
                                "ts": float(state_writer._state.balance.timestamp or time.time()),
                                "wallet": float(state_writer._state.balance.total_balance),
                                "upnl": float(state_writer._state.balance.unrealized_pnl),
                                "equity": float(equity),
                            },
                        )
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.heartbeat_position_sync", _e)
                    try:
                        from engine.live.protection_slots import mark_exchange_algo_count

                        algos_all = await _call(
                            "OpenAlgoAll",
                            client.get_open_algo_orders(),
                            timeout_s=float(os.environ.get("OPEN_ORDERS_TIMEOUT_S", "6") or 6),
                        )
                        if isinstance(algos_all, list):
                            mark_exchange_algo_count(len(algos_all))
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.heartbeat_algo_count", _e)
                    # Wallet-aligned day ledger (income truth) — keep dashboard residual near 0
                    try:
                        if now_ts - last_wallet_ledger_ts >= float(wallet_ledger_interval_s):
                            last_wallet_ledger_ts = now_ts
                            from engine.wallet_ledger import (
                                build_day_ledger,
                                fetch_day_income,
                                load_jsonl,
                                local_day_bounds_ms,
                                write_ledger,
                            )

                            start_ms, end_ms, day_s = local_day_bounds_ms(now=now_ts)
                            income_rows = await _call(
                                "WalletIncome",
                                fetch_day_income(client, start_ms=start_ms, end_ms=end_ms),
                                timeout_s=float(os.environ.get("WALLET_LEDGER_TIMEOUT_S", "25") or 25),
                            )
                            if isinstance(income_rows, list):
                                equity_snaps = load_jsonl(Path(state_dir) / "equity_snapshots.jsonl")
                                local_trades = load_jsonl(Path(state_dir) / "trades.jsonl")
                                ledger = build_day_ledger(
                                    income_rows=income_rows,
                                    equity_snaps=equity_snaps,
                                    local_trades=local_trades,
                                    start_ms=start_ms,
                                    end_ms=end_ms,
                                    day=day_s,
                                )
                                write_ledger(Path(state_dir) / "wallet_day_ledger.json", ledger)
                                try:
                                    from engine.exchange_trade_book import upsert_realized_from_ledger

                                    n_book = upsert_realized_from_ledger(Path(state_dir), ledger)
                                    if n_book:
                                        logger.info("  [TradeBook] appended %d exchange realized rows", n_book)
                                except Exception as _e_tb:
                                    EXCEPTION_LOG.record("main.heartbeat_trade_book", _e_tb)
                                recon = ledger.get("recon") or {}
                                logger.info(
                                    "  [WalletLedger] day=%s wallet=%s income=%s residual=%s aligned=%s",
                                    day_s,
                                    recon.get("wallet_delta"),
                                    recon.get("income_total"),
                                    recon.get("residual_wallet_minus_income"),
                                    recon.get("aligned"),
                                )
                    except Exception as _e_wl:
                        EXCEPTION_LOG.record("main.heartbeat_wallet_ledger", _e_wl)
                    logger.info(
                        "  [Balance] total=$%.2f avail=$%.2f upnl=$%.2f",
                        state_writer._state.balance.total_balance,
                        state_writer._state.balance.available_balance,
                        state_writer._state.balance.unrealized_pnl,
                    )
                except Exception as e:
                    err_s = str(e)
                    if "timeout_using_cache" in err_s:
                        logger.warning("  [Balance] Sync jitter (cache kept): %s", err_s)
                    else:
                        logger.error("  [Balance] Sync failed: %s", e)
                    try:
                        # If we already wrote stale-marked balance above, don't clobber numbers.
                        if "timeout_using_cache" not in err_s:
                            state_writer._state.balance = mark_balance_sync_failed(
                                state_writer._state.balance, err_s
                            )
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.heartbeat_balance_fail_mark", _e)

            # 交易所持仓同步 (所有client模式通用，不区分private_api_enabled)
            exchange_positions = cached_positions or {}
            if client:
                if now_ts - last_position_sync_ts >= position_sync_interval_s or not cached_positions:
                    try:
                        try:
                            tmo = float(os.environ.get("POSITIONS_TIMEOUT_S", "10") or 10)
                        except Exception:
                            tmo = 10.0
                        sync_mode = str(os.environ.get("V5_POSITIONS_SYNC_MODE", "bulk") or "bulk").strip().lower()
                        try:
                            bulk_refresh_s = float(os.environ.get("V5_POSITIONS_BULK_REFRESH_SEC", "600") or 600)
                        except Exception:
                            bulk_refresh_s = 600.0
                        if bulk_refresh_s <= 0:
                            bulk_refresh_s = 600.0
                        from engine.live.position_caps import (
                            account_snapshot_usable,
                            count_local_agent_opens,
                            live_universe_symbols,
                            local_open_symbols,
                            positions_book_unknown,
                            positions_bulk_query_symbols,
                            should_refresh_positions_bulk,
                            stamp_bulk_positions_sync_ts,
                        )
                        book_unknown = bool(positions_book_unknown(state_writer))
                        do_bulk = should_refresh_positions_bulk(
                            sync_mode=sync_mode,
                            now_ts=now_ts,
                            last_bulk_ts=last_positions_bulk_sync_ts,
                            bulk_refresh_s=bulk_refresh_s,
                            cached_positions=cached_positions,
                            book_unknown=book_unknown,
                        )
                        if book_unknown:
                            try:
                                tmo = max(tmo, float(os.environ.get("POSITIONS_TIMEOUT_WHEN_BOOK_UNKNOWN_S", "40") or 40))
                            except Exception:
                                tmo = max(tmo, 40.0)
                        # 隧道/受限链路下全量 positionRisk(1k+ 行)必超时：
                        # 只查交易 universe 的单币小响应，任一失败即 fail-closed。
                        _pos_symbols = live_universe_symbols(agents.keys())
                        _local_open_syms = local_open_symbols(agents)
                        _query_syms = positions_bulk_query_symbols(
                            _pos_symbols,
                            book_unknown=book_unknown,
                            local_open_syms=_local_open_syms,
                        )
                        all_positions: list[dict[str, Any]] = []
                        positions_fetch_ok = False
                        _local_open_n = count_local_agent_opens(agents)
                        if account_snapshot_usable(fresh_account_positions, local_open_n=_local_open_n):
                            all_positions = list(fresh_account_positions or [])
                            positions_fetch_ok = True
                            logger.info("[Positions] authoritative from account snapshot n=%d", len(all_positions))
                        elif do_bulk:
                            if not _query_syms:
                                logger.warning("[Positions] bulk skipped — empty universe, keep UNKNOWN")
                            else:
                                if book_unknown and _query_syms != _pos_symbols:
                                    logger.info(
                                        "[Positions] UNKNOWN recovery query n=%d (local opens, not full universe)",
                                        len(_query_syms),
                                    )
                                resp = await _call(
                                    "Positions",
                                    client.get_positions(symbols=_query_syms),
                                    timeout_s=tmo,
                                )
                                if isinstance(resp, list):
                                    all_positions = resp
                                    positions_fetch_ok = True
                                else:
                                    logger.warning(
                                        "[Positions] bulk fetch returned %s — keeping previous exchange_positions",
                                        type(resp).__name__,
                                    )
                            last_positions_bulk_sync_ts = stamp_bulk_positions_sync_ts(
                                ok=positions_fetch_ok, now_ts=now_ts, prev_ts=last_positions_bulk_sync_ts
                            )
                        else:
                            try:
                                per_max = int(float(os.environ.get("V5_POSITIONS_PER_SYMBOL_MAX", "6") or 6))
                            except Exception:
                                per_max = 6
                            if per_max <= 0:
                                per_max = 6
                            # Only query lots this process still manages.
                            # A stale exchange_positions ghost (ORDI after user flatten)
                            # must not be re-queried: get_position() returns None on a
                            # real flat, which used to look like timeout and freeze all opens.
                            open_syms_prev = _local_open_syms
                            if len(open_syms_prev) > per_max:
                                if not _query_syms:
                                    logger.warning("[Positions] bulk fallback skipped — empty universe")
                                else:
                                    resp = await _call(
                                        "Positions",
                                        client.get_positions(symbols=_query_syms),
                                        timeout_s=tmo,
                                    )
                                    if isinstance(resp, list):
                                        all_positions = resp
                                        positions_fetch_ok = True
                                    else:
                                        logger.warning(
                                            "[Positions] bulk fallback returned %s — keeping previous exchange_positions",
                                            type(resp).__name__,
                                        )
                                last_positions_bulk_sync_ts = stamp_bulk_positions_sync_ts(
                                    ok=positions_fetch_ok, now_ts=now_ts, prev_ts=last_positions_bulk_sync_ts
                                )
                            elif open_syms_prev:
                                try:
                                    per_conc = int(float(os.environ.get("V5_POSITIONS_SYNC_CONCURRENCY", "3") or 3))
                                except Exception:
                                    per_conc = 3
                                if per_conc <= 0:
                                    per_conc = 1
                                sem_pos = asyncio.Semaphore(int(per_conc))
                                got: list[dict[str, Any]] = []
                                fetch_fail = 0

                                async def _one(sym0: str) -> None:
                                    nonlocal fetch_fail
                                    async with sem_pos:
                                        r0 = await _call(f"Pos:{sym0}", client.get_position(sym0), timeout_s=tmo)
                                        if isinstance(r0, dict) and r0:
                                            got.append(r0)
                                        else:
                                            fetch_fail += 1

                                await asyncio.gather(*[asyncio.create_task(_one(s)) for s in open_syms_prev], return_exceptions=True)
                                all_positions = got
                                # Only treat as ok if we got at least one row, or all symbols reported flat
                                positions_fetch_ok = bool(got) or (fetch_fail == 0 and not open_syms_prev)
                                if (not positions_fetch_ok) and (not got):
                                    logger.warning(
                                        "[Positions] per-symbol fetch empty/failed (%d fails) — keeping previous",
                                        int(fetch_fail),
                                    )
                            else:
                                # No local opens. Stale cache is not an open book — do not
                                # mark POSITIONS_UNKNOWN and block the night's trading.
                                all_positions = []
                                positions_fetch_ok = True
                                logger.info("[Positions] no local opens — empty book until next bulk")
                        if not isinstance(all_positions, list):
                            all_positions = []
                        # Runtime orphan adoption: exchange has open positions not in --symbols (or agent set)
                        # Runtime orphan adoption: exchange has open positions not in --symbols (or agent set)
                        try:
                            orphan_runtime_auto_include = str(os.environ.get("ORPHAN_AUTO_INCLUDE", "1") or "1").strip().lower() not in {
                                "0",
                                "false",
                                "no",
                                "off",
                            }
                            if (
                                positions_fetch_ok
                                and (not dry_run)
                                and orphan_runtime_auto_include
                                and state_writer
                                and getattr(state_writer, "_state", None) is not None
                            ):
                                open_syms: set[str] = set()
                                for p in (all_positions or []):
                                    try:
                                        amt = float(p.get("positionAmt", 0) or 0.0)
                                    except (TypeError, ValueError):
                                        continue
                                    if abs(amt) <= 1e-12:
                                        continue
                                    sym0 = str(p.get("symbol") or "").upper().strip()
                                    if sym0 and sym0.endswith("USDT"):
                                        open_syms.add(sym0)
                                missing = sorted(open_syms.difference({str(s).upper().strip() for s in agents.keys()}))
                                if missing:
                                    missing_unknown: list[str] = []
                                    if missing:
                                        try:
                                            _maybe_trigger_position_reconcile_cooldown(
                                                state_dir=state_dir,
                                                reason="PositionReconcile:ORPHAN_OPEN_POSITION:" + ",".join(missing[:6]),
                                            )
                                        except Exception as _e:
                                            EXCEPTION_LOG.record("main.heartbeat_pos_sync_detail", _e)
                                        for sym0 in missing:
                                            if sym0 in agents:
                                                continue
                                            created = False
                                            try:
                                                base_coin = sym0.replace("USDT", "")
                                                trader = build_v5_trader(base_coin, symbol=sym0, strategy_paths=strategy_paths)
                                                agents[sym0] = V5TradingAgent(
                                                    symbol=sym0,
                                                    trader=trader,
                                                    binance_client=client,
                                                    dry_run=dry_run,
                                                    leverage=leverage,
                                                    max_notional_usd=max_notional_usd,
                                                    risk_usd=risk_usd,
                                                    state_writer=state_writer,
                                                    orphan_only=True,
                                                )
                                                created = True
                                                try:
                                                    state_writer._state.agents[str(sym0).upper().strip()] = dash_state.AgentSnapshot(
                                                        symbol=str(sym0).upper().strip(),
                                                        ready=False,
                                                        bar_count=0,
                                                        price=0.0,
                                                        omega=0.0,
                                                        leverage=int(leverage),
                                                        timestamp=time.time(),
                                                    )
                                                except Exception as _e:
                                                    EXCEPTION_LOG.record("main.heartbeat_pos_sync_detail_2", _e)
                                                logger.warning("[ORPHAN] Runtime adopted exchange position with orphan-only agent: %s", sym0)
                                            except Exception as e:
                                                logger.error("[%s] Runtime orphan-only agent create failed: %s", sym0, e)
                                                missing_unknown.append(sym0)
                                            if created:
                                                try:
                                                    boot_tmo = float(os.environ.get("ORPHAN_BOOTSTRAP_TIMEOUT_S", "8") or 8)
                                                except Exception:
                                                    boot_tmo = 8.0
                                                try:
                                                    await asyncio.wait_for(agents[sym0].bootstrap_existing_exchange_position(), timeout=float(max(2.0, boot_tmo)))
                                                except Exception as _e:
                                                    EXCEPTION_LOG.record("main.heartbeat_orphan_bootstrap", _e)
                                        try:
                                            state_writer.flush()
                                        except Exception as _e:
                                            EXCEPTION_LOG.record("main.heartbeat_pos_sync_flush", _e)
                                    if missing_unknown:
                                        logger.error(
                                            "[ORPHAN] Exchange has open positions for unknown symbols (no config), manual intervention required: %s",
                                            ", ".join(missing_unknown),
                                        )
                        except Exception as e:
                            logger.warning("[ORPHAN] Runtime scan failed: %s", e)
                        if positions_fetch_ok:
                            try:
                                from engine.live.position_caps import mark_positions_authoritative
                                mark_positions_authoritative(state_writer)
                            except Exception as _e:
                                EXCEPTION_LOG.record("main.heartbeat_mark_positions_authoritative", _e)
                        else:
                            try:
                                from engine.live.position_caps import mark_positions_unknown
                                mark_positions_unknown("positions_fetch_timeout_or_fail", state_writer)
                            except Exception as _e:
                                EXCEPTION_LOG.record("main.heartbeat_mark_positions_unknown", _e)
                        if positions_fetch_ok and state_writer and getattr(state_writer, "_state", None) is not None:
                            from engine.live.position_caps import (
                                apply_mark_fallback,
                                merge_position_mark_detail,
                                normalize_exchange_position_row,
                                prefer_open_position_row,
                            )
                            open_syms = []
                            for raw in all_positions or []:
                                n0 = normalize_exchange_position_row(raw)
                                if abs(float(n0.get("positionAmt") or 0.0)) > 1e-12 and n0.get("symbol"):
                                    open_syms.append(str(n0["symbol"]))
                            open_syms = sorted(set(open_syms))
                            detail_by: dict[str, dict] = {}
                            if open_syms and client:
                                try:
                                    detail = await _call(
                                        "PosMark",
                                        client.get_positions(symbols=open_syms),
                                        timeout_s=min(12.0, max(6.0, float(tmo))),
                                    )
                                    if isinstance(detail, list):
                                        for d in detail:
                                            dn = normalize_exchange_position_row(d)
                                            if dn.get("symbol"):
                                                sym_d = str(dn["symbol"])
                                                detail_by[sym_d] = prefer_open_position_row(
                                                    detail_by.get(sym_d), d
                                                )
                                except Exception as _e:
                                    EXCEPTION_LOG.record("main.heartbeat_pos_mark_enrich", _e)
                            mapped: dict[str, ExchangePosition] = {}
                            for raw in all_positions or []:
                                n = normalize_exchange_position_row(raw)
                                sym = str(n.get("symbol") or "")
                                amt = float(n.get("positionAmt") or 0.0)
                                if not sym or abs(amt) <= 1e-12:
                                    continue
                                merged = merge_position_mark_detail(raw, detail_by.get(sym))
                                if float(normalize_exchange_position_row(merged).get("markPrice") or 0.0) <= 0:
                                    ag = (agents or {}).get(sym)
                                    px = 0.0
                                    try:
                                        px = float(getattr(getattr(ag, "state", None), "price", 0.0) or 0.0)
                                    except Exception:
                                        px = 0.0
                                    if px > 0:
                                        merged = apply_mark_fallback(merged, px)
                                n = normalize_exchange_position_row(merged)
                                amt = float(n.get("positionAmt") or 0.0)
                                if abs(amt) <= 1e-12:
                                    continue
                                mapped[sym] = ExchangePosition(
                                    symbol=sym,
                                    side=("BUY" if amt > 0 else "SELL"),
                                    quantity=abs(amt),
                                    entry_price=float(n.get("entryPrice") or 0.0),
                                    unrealized_pnl=float(n.get("unRealizedProfit") or 0.0),
                                    leverage=int(float(n.get("leverage") or 0.0)),
                                    margin_type=str(n.get("marginType") or ""),
                                    isolated_margin=float(n.get("isolatedMargin") or 0.0),
                                    mark_price=float(n.get("markPrice") or 0.0),
                                    liquidation_price=float(n.get("liquidationPrice") or 0.0),
                                    update_time=float(n.get("updateTime") or 0.0),
                                )
                            state_writer._state.exchange_positions = mapped
                        if positions_fetch_ok:
                            try:
                                from engine.live.incident_sm import note_position_ok
                                note_position_ok()
                            except Exception:
                                pass
                            now_sample = time.time()
                            refreshed_positions = {}
                            for p in all_positions:
                                if str(p.get("symbol", "")) not in agents:
                                    continue
                                if float(p.get("positionAmt", 0) or 0) == 0:
                                    continue
                                row = dict(p)
                                row["_sampled_at"] = now_sample
                                refreshed_positions[str(p.get("symbol"))] = row
                            cached_positions = {sym: refreshed_positions.get(sym) for sym in agents.keys()}
                            # 权威账本对账：清除本地幽灵仓位（不产生虚构交易记录）
                            try:
                                recon_enable = str(
                                    os.environ.get("V5_POSITIONS_RECONCILE_ENABLE", "1") or "1"
                                ).strip().lower() not in {"0", "false", "no", "off"}
                            except Exception:
                                recon_enable = True
                            if recon_enable:
                                open_map = {
                                    str(p.get("symbol", "") or "").upper().strip(): (
                                        "LONG" if float(p.get("positionAmt", 0) or 0.0) > 0 else "SHORT"
                                    )
                                    for p in (all_positions or [])
                                    if abs(float(p.get("positionAmt", 0) or 0.0)) > 1e-12
                                }
                                # A successful account/bulk snapshot is authoritative.
                                # If per-symbol bootstrap timed out during restart, adopt
                                # the real open directly from this snapshot before any
                                # local-flat reconciliation.
                                open_rows = {
                                    str(p.get("symbol", "") or "").upper().strip(): p
                                    for p in (all_positions or [])
                                    if abs(float(p.get("positionAmt", 0) or 0.0)) > 1e-12
                                }
                                for sym, row in open_rows.items():
                                    ag = (agents or {}).get(sym)
                                    if ag is None:
                                        continue
                                    local_open = bool(
                                        getattr(getattr(ag, "state", None), "position_open", False)
                                        or getattr(getattr(ag, "trader", None), "has_position", False)
                                    )
                                    if local_open:
                                        continue
                                    try:
                                        await ag.bootstrap_existing_exchange_position(
                                            dict(row),
                                            restore_protection=False,
                                        )
                                        logger.warning(
                                            "[Positions] adopted authoritative snapshot symbol=%s",
                                            sym,
                                        )
                                    except Exception as _e:
                                        EXCEPTION_LOG.record("main.heartbeat_pos_adopt", _e)
                                for ag in (agents or {}).values():
                                    try:
                                        await ag.reconcile_against_authoritative_book(open_map)
                                    except Exception as _e:
                                        EXCEPTION_LOG.record("main.heartbeat_pos_reconcile", _e)
                            try:
                                last_orphan = float(getattr(v5_heartbeat_loop, "_last_orphan_algo_sweep_ts", 0.0) or 0.0)
                                if now_ts - last_orphan >= 30.0:
                                    picker = next((ag for ag in (agents or {}).values() if getattr(ag, "client", None)), None)
                                    if picker is not None:
                                        n_orph = await picker._release_orphan_stop_slots(
                                            agents=agents,
                                            book_authoritative=True,
                                            now=now_ts,
                                        )
                                        v5_heartbeat_loop._last_orphan_algo_sweep_ts = now_ts
                                        if int(n_orph or 0) > 0:
                                            logger.warning(
                                                "[Orders] cancelled %d leftover algo/conditional orders on flat symbols",
                                                int(n_orph),
                                            )
                            except Exception as _e:
                                EXCEPTION_LOG.record("main.heartbeat_orphan_algo_sweep", _e)
                        else:
                            try:
                                from engine.live.incident_sm import note_position_unknown
                                note_position_unknown("positions_fetch_not_ok")
                            except Exception:
                                pass
                            try:
                                for _sym, _ag in (agents or {}).items():
                                    _c = float(getattr(_ag, "_last_close_fill_ts", 0.0) or 0.0)
                                    _o = float(getattr(_ag, "_last_open_fill_ts", 0.0) or 0.0)
                                    if _c > 0 and _c >= _o:
                                        (cached_positions or {}).pop(_sym, None)
                                        try:
                                            getattr(state_writer._state, "exchange_positions", {}).pop(_sym, None)
                                        except Exception:
                                            pass
                            except Exception:
                                pass
                            if not cached_positions:
                                # Seed cache from last good state snapshot so smart mode can retry known opens
                                try:
                                    seeded: dict[str, Any] = {}
                                    for sym0, ep0 in (getattr(state_writer._state, "exchange_positions", {}) or {}).items():
                                        q0 = float(getattr(ep0, "quantity", 0.0) or 0.0)
                                        if abs(q0) <= 1e-12:
                                            continue
                                        _ag_seed = (agents or {}).get(str(sym0)) or (agents or {}).get(str(sym0).upper())
                                        _c0 = float(getattr(_ag_seed, "_last_close_fill_ts", 0.0) or 0.0) if _ag_seed is not None else 0.0
                                        _o0 = float(getattr(_ag_seed, "_last_open_fill_ts", 0.0) or 0.0) if _ag_seed is not None else 0.0
                                        if _c0 > 0 and _c0 >= _o0:
                                            continue
                                        side0 = str(getattr(ep0, "side", "") or "").upper()
                                        amt = q0 if side0 in {"BUY", "LONG"} else -q0
                                        seeded[str(sym0)] = {
                                            "symbol": str(sym0),
                                            "positionAmt": amt,
                                            "entryPrice": float(getattr(ep0, "entry_price", 0.0) or 0.0),
                                            "unRealizedProfit": float(getattr(ep0, "unrealized_pnl", 0.0) or 0.0),
                                            "leverage": float(getattr(ep0, "leverage", 0.0) or 0.0),
                                            "markPrice": float(getattr(ep0, "mark_price", 0.0) or 0.0),
                                        }
                                    if seeded:
                                        cached_positions = {sym: seeded.get(sym) for sym in agents.keys()}
                                except Exception as _e:
                                    EXCEPTION_LOG.record("main.heartbeat_seed_cached_positions", _e)
                        if positions_fetch_ok and (not STRATEGY_PARITY_MODE) and LIVE_ENABLE_GRM and (not PURE_EXECUTOR_MODE):
                            try:
                                grm = get_global_risk_manager()
                                grm.reset()
                                for p in (all_positions or []):
                                    try:
                                        amt = float(p.get("positionAmt", 0) or 0.0)
                                    except Exception:
                                        amt = 0.0
                                    if abs(amt) <= 1e-12:
                                        continue
                                    sym = str(p.get("symbol") or "").upper().strip()
                                    if not sym:
                                        continue
                                    try:
                                        lev = float(p.get("leverage", 0) or 0.0)
                                    except Exception:
                                        lev = 0.0
                                    if lev <= 0:
                                        lev = float(DEFAULT_LEVERAGE)
                                    try:
                                        mark = float(p.get("markPrice", 0) or 0.0)
                                    except Exception:
                                        mark = 0.0
                                    try:
                                        entry = float(p.get("entryPrice", 0) or 0.0)
                                    except Exception:
                                        entry = 0.0
                                    px = mark if mark > 0 else entry
                                    notional = abs(float(amt)) * float(px) if px > 0 else 0.0
                                    try:
                                        margin = float(p.get("isolatedMargin", 0) or 0.0)
                                    except Exception:
                                        margin = 0.0
                                    # 开仓保证金优先用名义/杠杆，避免 isolatedMargin 随盈亏漂移扭曲全仓 ROI
                                    if notional > 0 and lev > 0:
                                        open_margin = float(notional) / float(lev)
                                        if margin <= 0 or abs(margin - open_margin) / max(open_margin, 1e-9) > 0.35:
                                            margin = open_margin
                                    try:
                                        upnl = float(p.get("unRealizedProfit", 0) or 0.0)
                                    except Exception:
                                        upnl = 0.0
                                    grm.add_position(
                                        CoinPosition(
                                            symbol=sym,
                                            notional=float(notional),
                                            margin=float(margin),
                                            leverage=float(lev),
                                            omega=0.0,
                                            tier="A",
                                            unrealized_pnl=float(upnl),
                                        )
                                    )
                            except Exception as _e:
                                EXCEPTION_LOG.record("main.heartbeat_position_snapshot", _e)
                        last_position_sync_ts = now_ts
                        # 超限强制回落：总仓≤6、同向≤4（评分最低优先平）
                        try:
                            from engine.live.position_caps import (
                                count_exchange_open,
                                count_exchange_same_dir,
                                mark_cull_open_pause,
                                max_same_direction,
                                max_total_positions,
                                pick_cull_victims,
                                positions_book_unknown,
                            )
                            mt = max_total_positions()
                            ms = max_same_direction()
                            if positions_book_unknown(state_writer):
                                logger.warning("[Positions] POSITIONS_UNKNOWN — skip cap cull, do not flatten")
                                total_now = -1
                            else:
                                # Cull only on exchange truth. Ghost snapshots must not flatten real positions.
                                total_now = count_exchange_open(state_writer)
                            long_n = count_exchange_same_dir(state_writer, "LONG")
                            short_n = count_exchange_same_dir(state_writer, "SHORT")
                            counter_n = 0
                            counter_keep = 1
                            counter_side = ""
                            try:
                                from engine.live.open_quality import (
                                    confirmed_counter_side,
                                    max_weak_bias_counter_positions,
                                )
                                counter_side = str(confirmed_counter_side() or "")
                                counter_keep = int(max_weak_bias_counter_positions())
                                if counter_side in {"LONG", "SHORT"} and total_now >= 0:
                                    counter_n = count_exchange_same_dir(state_writer, counter_side)
                            except Exception:
                                counter_side = ""
                            if total_now > mt or long_n > ms or short_n > ms:
                                skip_cull = False
                                try:
                                    pause_en = str(
                                        os.environ.get("V5_CAP_CULL_PAUSE_CONSERVATIVE", "1") or "1"
                                    ).strip().lower()
                                    if pause_en in {"1", "true", "yes", "y", "on"}:
                                        from engine.regime_trace import (
                                            read_regime_live_snapshot,
                                            regime_trace_env_params,
                                        )

                                        snap = read_regime_live_snapshot(state_writer._dir)
                                        params = regime_trace_env_params()
                                        max_age = float(params.get("live_max_age_sec") or 120.0)
                                        ts_snap = float(snap.get("ts") or 0.0)
                                        if (
                                            snap
                                            and not bool(snap.get("data_insufficient"))
                                            and bool(snap.get("conservative_recommended"))
                                            and ts_snap > 0
                                            and (time.time() - ts_snap) <= max_age
                                        ):
                                            skip_cull = True
                                            logger.warning(
                                                "[CAP] Skip cull: conservative regime active (codes=%s)",
                                                ",".join(snap.get("reason_codes") or []),
                                            )
                                except Exception as _ce:
                                    EXCEPTION_LOG.record("main.heartbeat_cap_cull_pause", _ce)
                                if skip_cull:
                                    victims = []
                                else:
                                    victims = pick_cull_victims(state_writer, max_total=mt, max_same=ms)
                                if victims:
                                    logger.warning(
                                        "[CAP] Over limit total=%d(long=%d,short=%d) cap=%d/%d counter=%s/%d keep=%d — culling %s",
                                        total_now, long_n, short_n, mt, ms,
                                        counter_side or "-", counter_n, counter_keep, ",".join(victims),
                                    )
                                    for vsym in victims:
                                        try:
                                            ag = agents.get(vsym) or agents.get(str(vsym).upper())
                                            if ag is not None and hasattr(ag, "_close_position_by_symbol"):
                                                await ag._close_position_by_symbol(vsym, reason="CAP_CULL")
                                            elif client is not None:
                                                from engine.live.protection_sm import guarded_close

                                                await guarded_close(
                                                    client,
                                                    state_dir,
                                                    vsym,
                                                    "",
                                                    reason="CAP_CULL",
                                                    coid=f"V5C_CAP_{vsym}_{int(time.time()*1000)}"[:36],
                                                )
                                        except Exception as _ce:
                                            EXCEPTION_LOG.record("main.heartbeat_cap_cull", _ce)
                                    mark_cull_open_pause(n_victims=len(victims))
                        except Exception as _e:
                            EXCEPTION_LOG.record("main.heartbeat_cap_enforce", _e)
                    except Exception as e:
                        logger.warning("[Positions] get_positions reconcile failed: %s", e)
                exchange_positions = cached_positions
                if positions_fetch_ok:
                    try:
                        from engine.live.protection_slots import reconcile_unprotected_flats

                        open_syms: set[str] = set()
                        for _s, _row in (exchange_positions or {}).items():
                            try:
                                _amt = abs(float((_row or {}).get("positionAmt") or (_row or {}).get("position_amt") or 0.0))
                            except (TypeError, ValueError, AttributeError):
                                _amt = 0.0
                            if _amt > 1e-12:
                                open_syms.add(str(_s or "").upper().strip())
                        _cleared = reconcile_unprotected_flats(open_syms, positions_known=True)
                        if _cleared:
                            logger.warning("[UNPROTECTED] cleared flat latches: %s", ",".join(_cleared))
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.heartbeat_unprotected_reconcile", _e)
                else:
                    logger.warning(
                        "[UNPROTECTED] keeping latches: exchange position book is not authoritative"
                    )
            elif dry_run:
                if not initial_balance_saved:
                    state_writer._state.balance.initial_balance = 10000.0
                    initial_balance_saved = True
                    logger.info("  [Balance] Initial balance saved (dry run): $10000.00")
                state_writer._state.balance = AccountBalance(
                    total_balance=10000.0,
                    available_balance=8500.0,
                    margin_used=1200.0,
                    unrealized_pnl=300.0,
                    margin_ratio=0.12,
                    initial_balance=state_writer._state.balance.initial_balance,
                    timestamp=time.time(),
                )

            if client:
                unready_agents = [agent for agent in agents.values() if not agent.is_ready]
                if unready_agents and now_ts - last_recovery_init_ts >= recovery_init_interval_s:
                    recovery_batch = unready_agents[:recovery_init_batch_size]
                    logger.warning(
                        "Attempting recovery initialization for %d/%d unready agents...",
                        len(recovery_batch),
                        len(unready_agents),
                    )
                    for agent in recovery_batch:
                        try:
                            try:
                                tmo = float(os.environ.get("RECOVERY_INIT_TIMEOUT_S", "12") or 12)
                            except Exception:
                                tmo = 12.0
                            klines = await _call(f"Recovery3m:{agent.symbol}", client.get_klines(agent.symbol, interval="3m", limit=history_klines_limit(1500)), timeout_s=tmo)
                            trend_klines_1h = await _call(f"Recovery1h:{agent.symbol}", client.get_klines(agent.symbol, interval="1h", limit=24 * 30), timeout_s=tmo)
                            htf_klines_4h = None
                            for htf_attempt in range(2):
                                htf_klines_4h = await _call(
                                    f"Recovery4h:{agent.symbol}:{htf_attempt + 1}",
                                    client.get_klines(agent.symbol, interval="4h", limit=500),
                                    timeout_s=max(25.0, tmo),
                                )
                                if isinstance(htf_klines_4h, list) and htf_klines_4h:
                                    break
                                if htf_attempt == 0:
                                    await asyncio.sleep(0.5)
                            if not isinstance(klines, list) or not klines:
                                raise RuntimeError("empty klines")
                            await agent.initialize(klines, trend_klines_1h, htf_klines_4h)
                            await asyncio.sleep(recovery_init_pace_s)
                        except Exception as e:
                            logger.warning("[%s] recovery initialize failed: %s", agent.symbol, e)
                    last_recovery_init_ts = now_ts

            if client and (not dry_run):
                try:
                    drop_orphans: list[str] = []
                    for sym, agent in list(agents.items()):
                        if not bool(getattr(agent, "orphan_only", False)):
                            continue
                        p = (exchange_positions or {}).get(sym)
                        amt = 0.0
                        try:
                            amt = float((p or {}).get("positionAmt", 0) or 0.0)
                        except (TypeError, ValueError):
                            amt = 0.0
                        if abs(amt) <= 1e-12:
                            drop_orphans.append(sym)
                    for sym in drop_orphans:
                        agents.pop(sym, None)
                        logger.warning("[ORPHAN] Removed orphan-only agent after position closed: %s", sym)
                except Exception as _e:
                    EXCEPTION_LOG.record("main.heartbeat_orphan_removal", _e)

            active_symbols = set(agents.keys())
            account_open_orders = None
            account_algo_orders = None
            if client and private_api_enabled:
                try:
                    try:
                        tmo = float(os.environ.get("OPEN_ORDERS_TIMEOUT_S", "6") or 6)
                    except Exception:
                        tmo = 6.0
                    try:
                        fetch_attempts = int(os.environ.get("V5_PROTECTION_BOOK_FETCH_ATTEMPTS", "2") or 2)
                    except Exception:
                        fetch_attempts = 2
                    fetch_attempts = max(1, min(fetch_attempts, 3))
                    try:
                        round_budget = float(os.environ.get("V5_PROTECTION_BOOK_ROUND_BUDGET_S", "20") or 20)
                    except Exception:
                        round_budget = 20.0
                    round_budget = max(6.0, min(round_budget, 40.0))

                    async def _fetch_once(tag: str, factory):
                        last = None
                        deadline = time.monotonic() + round_budget
                        for attempt in range(fetch_attempts):
                            remain = deadline - time.monotonic()
                            if remain <= 0.5:
                                logger.warning("[PROTECTION] book round budget exhausted at %s", tag)
                                return last
                            last = await _call(tag, factory(), timeout_s=min(tmo, remain))
                            if isinstance(last, list):
                                return last
                            if attempt + 1 < fetch_attempts:
                                pause = min(0.35 * (attempt + 1), max(0.0, deadline - time.monotonic()))
                                if pause > 0:
                                    await asyncio.sleep(pause)
                        return last

                    # Do not let a stalled regular-order endpoint consume the
                    # entire round before the algo-stop endpoint is queried.
                    account_open_orders, account_algo_orders = await asyncio.gather(
                        _fetch_once("OpenOrders", lambda: client.get_open_orders()),
                        _fetch_once("OpenAlgo", lambda: client.get_open_algo_orders()),
                    )
                except Exception:
                    logger.exception("[PROTECTION] account book fetch failed")
                    account_open_orders = None
                    account_algo_orders = None
            if state_writer and getattr(state_writer, "_state", None):
                _hedge = getattr(client, "hedge_mode", None) if client else None
                try:
                    from engine.live.portfolio_risk_budget import (
                        collect_close_evidence,
                        reconcile_reservations,
                        sync_risk_book,
                    )

                    if client and private_api_enabled:
                        await asyncio.wait_for(
                            reconcile_reservations(client, state_dir, state_writer=state_writer), timeout=15.0
                        )
                        await asyncio.wait_for(collect_close_evidence(client, state_dir), timeout=15.0)
                    sync_risk_book(
                        state_writer,
                        state_dir,
                        open_orders=account_open_orders,
                        algo_orders=account_algo_orders,
                        hedge=_hedge,
                    )
                except Exception as _e:
                    EXCEPTION_LOG.record("heartbeat.risk_budget", _e)
                try:
                    from engine.live.protection_sm import observe_account, verify_exits, verify_pending

                    observe_account(
                        state_writer,
                        state_dir,
                        open_orders=account_open_orders,
                        algo_orders=account_algo_orders,
                        hedge=_hedge,
                    )
                    if client and private_api_enabled:
                        await asyncio.wait_for(verify_pending(client, state_dir), timeout=15.0)
                        await asyncio.wait_for(verify_exits(client, state_dir), timeout=15.0)
                except Exception as _e:
                    EXCEPTION_LOG.record("heartbeat.protection_sm", _e)

            for sym, agent in agents.items():
                try:
                    status = agent.get_status()
                    try:
                        if abort_tentative_paper_ghost(agent):
                            status = agent.get_status()
                            logger.warning(
                                "[%s] Tentative paper ghost aborted (unconfirmed qty=0)",
                                sym,
                            )
                    except Exception as _e:
                        EXCEPTION_LOG.record("heartbeat.abort_paper_ghost", _e)
                    last_reject_reason = ""
                    last_signal = "NONE"
                    if state_writer and getattr(state_writer, "_state", None):
                        for _sig in reversed(state_writer._state.signals):
                            if _sig.symbol != sym:
                                continue
                            last_signal = str(getattr(_sig, "action", "") or "").strip().upper() or "V5"
                            if str(getattr(_sig, "action", "") or "").lower() in {"rejected", "cooldown", "pending", "filtered"}:
                                last_reject_reason = str(getattr(_sig, "reject_reason", "") or "")
                            break
                    if not last_reject_reason:
                        last_reject_reason = str((status.get("v5_state", {}) or {}).get("last_open_block_reason", "") or "")
                    default_leverage = getattr(agent, "leverage", DEFAULT_LEVERAGE)
                    v5_state = status.get("v5_state", {})
                    indicators = v5_state.get("indicators", {})
                    omega = indicators.get("omega", 0.0) if indicators else 0.0
                    omega_display = float(omega or 0.0)
                    try:
                        kappa_display = float((indicators.get("kappa_mom5", 0.0) if indicators else 0.0) or 0.0)
                    except Exception:
                        kappa_display = 0.0
                    try:
                        atr_14 = float((indicators.get("atr", 0.0) if indicators else 0.0) or 0.0)
                    except Exception:
                        atr_14 = 0.0
                    try:
                        volume = float((indicators.get("bar_volume", 0.0) if indicators else 0.0) or 0.0)
                    except Exception:
                        volume = 0.0
                    try:
                        entity = float((indicators.get("turnover_ratio_20", indicators.get("v_ratio", 0.0)) if indicators else 0.0) or 0.0)
                    except Exception:
                        entity = 0.0
                    position = v5_state.get("position") or {}
                    ticker_data = ticker_24h.get(sym, {})
                    price_change_pct = float(ticker_data.get("priceChangePercent", status.get("price_change_percent", 0.0)) or 0.0)
                    try:
                        from engine.cn_session_breadth import session_pct_enabled
                        if session_pct_enabled():
                            cn_px = BreadthManager.get_instance().try_change_pct(sym)
                            if cn_px is not None:
                                price_change_pct = float(cn_px)
                    except Exception:
                        pass
                    last_price = float(ticker_data.get("lastPrice", status.get("last_price", 0.0)) or 0.0)

                    exchange_position_open = None
                    exchange_position_side = None
                    exchange_position_qty = None
                    exchange_entry_price = None
                    exchange_upnl = None
                    exchange_leverage = None
                    exchange_update_time = 0.0
                    locally_closed_overridden = False
                    override_exchange_update_ts = 0.0
                    if client and private_api_enabled:
                        close_ts = float(getattr(agent, "_last_close_fill_ts", 0.0) or 0.0)
                        open_ts = float(getattr(agent, "_last_open_fill_ts", 0.0) or 0.0)
                        locally_closed = close_ts > 0 and close_ts >= open_ts
                        pos_row = exchange_positions.get(sym)
                        if locally_closed and pos_row:
                            from engine.live.position_freshness import discard_stale_open_row

                            pos_row, stale_why = discard_stale_open_row(
                                pos_row, close_ts=close_ts, open_ts=open_ts,
                            )
                            if stale_why == "STALE_OPEN_BEFORE_CLOSE":
                                logger.warning(
                                    "[%s] stale OPEN snapshot ignored vs close_ts=%.3f (%s)",
                                    sym,
                                    close_ts,
                                    stale_why,
                                )
                                try:
                                    exchange_positions.pop(sym, None)
                                    (cached_positions or {}).pop(sym, None)
                                except Exception:
                                    pass
                            elif pos_row is not None:
                                locally_closed = False
                                locally_closed_overridden = True
                                try:
                                    override_exchange_update_ts = float((pos_row or {}).get("updateTime", 0) or 0.0)
                                except (TypeError, ValueError):
                                    override_exchange_update_ts = 0.0
                                try:
                                    agent._last_close_fill_ts = 0.0
                                except Exception:
                                    pass
                                logger.warning(
                                    "[%s] LOCAL_CLOSED overridden; exchange newer than close qty=%.8f update_ts=%.3f",
                                    sym,
                                    abs(float((pos_row or {}).get("positionAmt", 0) or 0)),
                                    float(override_exchange_update_ts or 0.0),
                                )
                        if locally_closed:
                            try:
                                # Only evict after we have a flat exchange row.
                                if (not pos_row) or abs(float((pos_row or {}).get("positionAmt", 0) or 0)) <= 1e-12:
                                    exchange_positions.pop(sym, None)
                            except Exception:
                                pass
                            try:
                                if (not pos_row) or abs(float((pos_row or {}).get("positionAmt", 0) or 0)) <= 1e-12:
                                    (cached_positions or {}).pop(sym, None)
                            except Exception:
                                pass
                            try:
                                if (not pos_row) or abs(float((pos_row or {}).get("positionAmt", 0) or 0)) <= 1e-12:
                                    getattr(state_writer._state, "exchange_positions", {}).pop(sym, None)
                            except Exception:
                                pass
                        pos_api_down = False
                        try:
                            from engine.live.incident_sm import position_api_down
                            pos_api_down = bool(position_api_down())
                        except Exception:
                            pos_api_down = False
                        pos = exchange_positions.get(sym) if not locally_closed else None
                        if pos_api_down:
                            # Stale cache is not an open position. Do not restore from it.
                            exchange_position_open = None
                        elif pos:
                            amt = float(pos.get("positionAmt", 0) or 0)
                            exchange_position_open = amt != 0
                            exchange_position_side = "BUY" if amt > 0 else "SELL"
                            exchange_position_qty = abs(amt)
                            exchange_entry_price = float(pos.get("entryPrice", 0) or 0)
                            exchange_upnl = float(pos.get("unRealizedProfit", 0) or 0)
                            exchange_leverage = int(pos.get("leverage", 0) or 0)
                            exchange_update_time = float(pos.get("updateTime", 0) or 0)
                            agent._exchange_desync_miss_count = 0
                            agent._desync_miss_streak = 0  # 交易所确认有持仓, 重置连续缺失计数
                        else:
                            exchange_position_open = False

                    if exchange_position_open is False and status.get("position_open"):
                        # demo 模式下 WS 不稳定, 增大 grace window 避免误平仓
                        _demo_mode = str(os.environ.get("V5_DEMO", "") or "").strip().lower() in {"1", "true", "yes", "y", "on"}
                        _default_grace = 300 if _demo_mode else 90
                        recent_fill_grace_sec = float(os.environ.get("EXCHANGE_DESYNC_GRACE_SEC", str(_default_grace)) or _default_grace)
                        if (time.time() - float(getattr(agent, "_last_open_fill_ts", 0.0) or 0.0)) < recent_fill_grace_sec:
                            agent._exchange_desync_miss_count = 0
                            logger.info(
                                "[%s] Desync check skipped: within recent fill grace window (%.0fs)",
                                sym,
                                recent_fill_grace_sec,
                            )
                        else:
                            confirmed_missing = True
                            if client and private_api_enabled:
                                try:
                                    direct_pos = await client.get_position(sym)
                                    if direct_pos and abs(float(direct_pos.get("positionAmt", 0) or 0.0)) > 1e-12:
                                        confirmed_missing = False
                                        exchange_position_open = True
                                        exchange_position_side = "BUY" if float(direct_pos.get("positionAmt", 0) or 0.0) > 0 else "SELL"
                                        exchange_position_qty = abs(float(direct_pos.get("positionAmt", 0) or 0.0))
                                        exchange_entry_price = float(direct_pos.get("entryPrice", 0) or 0.0)
                                        exchange_upnl = float(direct_pos.get("unRealizedProfit", 0) or 0.0)
                                        exchange_leverage = int(direct_pos.get("leverage", 0) or 0)
                                        exchange_update_time = float(direct_pos.get("updateTime", 0) or 0.0)
                                        pos = direct_pos
                                        try:
                                            exchange_positions[sym] = direct_pos
                                        except Exception:
                                            pass
                                        logger.warning("[%s] Desync cleared by direct exchange recheck: exchange position still exists", sym)
                                except Exception as e:
                                    confirmed_missing = False
                                    logger.warning("[%s] direct get_position recheck failed during desync handling: %s", sym, e)
                            if sym not in agent.trader._desync_fix_count:
                                agent.trader._desync_fix_count = {}
                            # demo 模式要求连续2次确认缺失才清理 (过滤WS单次抖动)
                            _desync_confirm_needed = 2 if _demo_mode else 1
                            agent._desync_miss_streak = getattr(agent, "_desync_miss_streak", 0) + 1
                            if confirmed_missing and agent._desync_miss_streak >= _desync_confirm_needed and agent.trader._desync_fix_count.get(sym, 0) < 3:
                                agent._desync_miss_streak = 0  # 重置计数
                                pos_obj = getattr(agent.trader, "_position", None)
                                local_confirmed = bool(
                                    pos_obj is not None and bool(getattr(pos_obj, "confirmed", False))
                                )
                                inflight_open = False
                                reserved = False
                                unconfirmed_age_s = 1e18
                                try:
                                    from engine.live.order_intent import symbol_has_inflight_open
                                    inflight_open = bool(symbol_has_inflight_open(sym))
                                except Exception:
                                    inflight_open = False
                                try:
                                    from engine.live.position_caps import has_open_reservation
                                    reserved = bool(has_open_reservation(sym))
                                except Exception:
                                    reserved = False
                                try:
                                    et = float(getattr(pos_obj, "entry_time", 0.0) or 0.0)
                                    if et > 1_000_000_000_000:
                                        et = et / 1000.0
                                    if et > 0:
                                        unconfirmed_age_s = max(0.0, time.time() - et)
                                except Exception:
                                    unconfirmed_age_s = 1e18
                                if (not local_confirmed) and pos_obj is not None and not should_abort_unconfirmed_desync(
                                    local_confirmed=local_confirmed,
                                    has_position_obj=True,
                                    inflight_open=inflight_open,
                                    reserved=reserved,
                                    unconfirmed_age_s=unconfirmed_age_s,
                                    grace_s=recent_fill_grace_sec,
                                ):
                                    logger.info(
                                        "[%s] Desync abort skipped: in-flight unconfirmed open inflight=%s reserved=%s age=%.1fs",
                                        sym,
                                        inflight_open,
                                        reserved,
                                        unconfirmed_age_s,
                                    )
                                    continue
                                logger.warning(
                                    "[%s] Position desync confirmed by direct recheck: internal=OPEN exchange=NONE confirmed=%s. Clearing local ghost.",
                                    sym,
                                    local_confirmed,
                                )
                                sync_local_position = dict(position or {}) if position else {}
                                fallback_exit_price = float(last_price or 0.0)
                                fallback_outcome = "sl"
                                backfill_added = 0
                                # Unconfirmed opens never hit the exchange — just abort, no fake trade.
                                if (not local_confirmed) and pos_obj is not None:
                                    try:
                                        agent.trader.abort_open()
                                        agent.trader.force_flatten()
                                        agent.trader.confirm_flatten_complete()
                                        clear_mark = getattr(agent, "_clear_open_fill_mark", None)
                                        if callable(clear_mark):
                                            clear_mark()
                                        agent.trader._desync_fix_count[sym] = agent.trader._desync_fix_count.get(sym, 0) + 1
                                        agent._exchange_desync_miss_count = 0
                                    except Exception as e:
                                        logger.warning("[%s] abort unconfirmed desync ghost failed: %s", sym, e)
                                    status["position_open"] = False
                                    status["position_side"] = "NONE"
                                    status["position_pnl"] = 0.0
                                    agent.state.position_open = False
                                    agent.state.entry_price = 0.0
                                    agent.state.unrealized_pnl = 0.0
                                    agent._close_pos_unknown = False
                                    continue

                                if state_writer and client:
                                    try:
                                        lookback_s = float(os.environ.get("TRADE_SYNC_LOOKBACK_SEC", "3600") or 3600)
                                        hard_lookback_s = float(os.environ.get("TRADE_SYNC_HARD_LOOKBACK_SEC", "21600") or 21600)
                                        now_ts = time.time()
                                        entry_ts = float(sync_local_position.get("entry_time", 0.0) or 0.0)
                                        if entry_ts > 0:
                                            start_ts = max(entry_ts - 120.0, now_ts - hard_lookback_s)
                                        else:
                                            start_ts = max(float(state_writer._state.system_start_time or 0.0), now_ts - lookback_s)
                                        backfill_added = await _backfill_trade_history_from_exchange(
                                            state_writer, client, [sym], start_ts,
                                        )
                                        if backfill_added > 0:
                                            for t in reversed(state_writer._state.trades):
                                                if t.symbol != sym:
                                                    continue
                                                if float(t.closed_at or 0.0) < now_ts - 120:
                                                    break
                                                if not str(getattr(t, "exit_reason_cn", "") or "").strip() or str(getattr(t, "exit_reason_cn", "") or "") == "历史补账":
                                                    t.exit_reason_cn = "交易所侧平仓同步"
                                            state_writer.flush()
                                        logger.info("[%s] Desync trade backfill: %d trades synced to dashboard", sym, backfill_added)
                                    except Exception as e:
                                        logger.warning("[%s] Desync trade backfill failed: %s", sym, e)

                                if backfill_added <= 0 and client and sync_local_position:
                                    try:
                                        fallback_outcome, fallback_exit_price = await agent._infer_sync_outcome(sync_local_position, fallback_exit_price)
                                        await agent._record_sync_trade(fallback_outcome, sync_local_position, fallback_exit_price)
                                        logger.info(
                                            "[%s] Desync fallback sync trade recorded before local flatten: outcome=%s exit=%.8f",
                                            sym,
                                            fallback_outcome,
                                            fallback_exit_price,
                                        )
                                    except Exception as e:
                                        logger.warning("[%s] Desync fallback sync trade failed: %s", sym, e)
                                # Mark SL cooldown after a desync-detected stop exit so the
                                # symbol cannot immediately re-open (fixes whipsaw loops
                                # where the exchange STOP fills before the strategy notices).
                                try:
                                    desync_outcome = fallback_outcome
                                    if backfill_added > 0:
                                        for t in reversed(state_writer._state.trades):
                                            if t.symbol != sym:
                                                continue
                                            if float(t.closed_at or 0.0) < now_ts - 120:
                                                break
                                            desync_outcome = str(getattr(t, "outcome", "") or fallback_outcome)
                                            break
                                    if str(desync_outcome).lower() in {"sl", "stop", "trail"}:
                                        desync_side_label = str(sync_local_position.get("side", "") or "").upper()
                                        from engine.live.open_quality import mark_sl_cooldown
                                        mark_sl_cooldown(sym, side=desync_side_label, reason="desync_stop_fill")
                                        logger.info("[%s] Desync SL cooldown marked (outcome=%s)", sym, desync_outcome)
                                except Exception as e:
                                    logger.warning("[%s] Desync SL cooldown mark failed: %s", sym, e)
                                try:
                                    agent.trader.force_flatten()
                                    agent.trader.confirm_flatten_complete()
                                    clear_mark = getattr(agent, "_clear_open_fill_mark", None)
                                    if callable(clear_mark):
                                        clear_mark()
                                    agent.trader._desync_fix_count[sym] = agent.trader._desync_fix_count.get(sym, 0) + 1
                                    agent._exchange_desync_miss_count = 0
                                except Exception as e:
                                    logger.warning("[%s] force_flatten failed: %s", sym, e)
                                status["position_open"] = False
                                status["position_side"] = "NONE"
                                status["position_pnl"] = 0.0
                                agent.state.position_open = False
                                agent.state.entry_price = 0.0
                                agent.state.unrealized_pnl = 0.0
                                agent._close_pos_unknown = False
                            elif confirmed_missing:
                                logger.warning("[%s] Desync already fixed %d times, skipping", sym, agent.trader._desync_fix_count.get(sym, 0))
                                logger.error("[%s] CRITICAL: Desync repeated %d times, requires manual review!", sym, agent.trader._desync_fix_count.get(sym, 0))

                    if exchange_position_open and not bool(status.get("position_open")):
                        try:
                            from engine.live.position_freshness import discard_stale_open_row
                            adopt_row = pos if isinstance(pos, dict) and pos else {
                                "positionAmt": (
                                    float(exchange_position_qty or 0.0)
                                    if str(exchange_position_side or "").upper() in {"BUY", "LONG"}
                                    else -float(exchange_position_qty or 0.0)
                                ),
                                "entryPrice": float(exchange_entry_price or 0.0),
                                "unRealizedProfit": float(exchange_upnl or 0.0),
                                "leverage": float(exchange_leverage or 0.0),
                                "updateTime": float(exchange_update_time or 0.0),
                                "symbol": str(sym),
                            }
                            kept, why = discard_stale_open_row(
                                adopt_row,
                                close_ts=float(getattr(agent, "_last_close_fill_ts", 0.0) or 0.0),
                                open_ts=float(getattr(agent, "_last_open_fill_ts", 0.0) or 0.0),
                            )
                            if kept is None and why == "STALE_OPEN_BEFORE_CLOSE":
                                logger.warning("[%s] skip orphan adopt: %s", sym, why)
                                exchange_position_open = False
                            else:
                                await agent._adopt_exchange_orphan_position(
                                    adopt_row,
                                    protective_orders=[],
                                )
                                status = agent.get_status()
                                v5_state = status.get("v5_state", {})
                                position = v5_state.get("position") or {}
                        except Exception as e:
                            logger.warning("[%s] heartbeat orphan adoption failed: %s", sym, e)

                    if exchange_position_open:
                        status["position_open"] = True
                        status["position_side"] = exchange_position_side or status.get("position_side")
                        status["position_pnl"] = exchange_upnl if exchange_upnl is not None else status.get("position_pnl")
                        agent._exchange_desync_miss_count = 0
                    if not status.get("position_open"):
                        status["position_side"] = "NONE"

                    if (not dry_run) and client and private_api_enabled and bool(status.get("position_open")) and exchange_position_open and pos:
                        mp = float(pos.get("mark_price", pos.get("markPrice", 0.0)) or 0.0)
                        if mp <= 0:
                            mp = float(last_price or 0.0)
                        if mp > 0:
                            # Dynamic trailing / profit-protect on mark (intra-bar).
                            try:
                                trail_fn = getattr(agent.trader, "maybe_dynamic_trail_by_mark", None)
                                if callable(trail_fn):
                                    for _evt in trail_fn(mark_price=mp, now_ts=time.time()) or []:
                                        await agent._process_event(_evt)
                            except Exception as e:
                                logger.warning("[%s] heartbeat mark trail failed: %s", sym, e)
                            try:
                                pp_fn = getattr(agent.trader, "maybe_profit_protect_by_mark", None)
                                if callable(pp_fn):
                                    for _evt in pp_fn(mark_price=mp, now_ts=time.time()) or []:
                                        await agent._process_event(_evt)
                            except Exception as e:
                                logger.warning("[%s] heartbeat profit protect failed: %s", sym, e)
                            hermes_sl_on = str(os.environ.get("V5_HERMES_STOPLOSS_ENABLE", "0") or "0").strip().lower() in {
                                "1", "true", "yes", "y", "on",
                            }
                            hermes_tp_on = str(os.environ.get("V5_HERMES_TAKEPROFIT_ENABLE", "0") or "0").strip().lower() in {
                                "1", "true", "yes", "y", "on",
                            }
                            if hermes_sl_on:
                                try:
                                    sl_fn = getattr(agent.trader, "maybe_hermes_stoploss_audit_by_mark", None)
                                    if callable(sl_fn):
                                        for _evt in sl_fn(mark_price=mp, now_ts=time.time()) or []:
                                            await agent._process_event(_evt)
                                except Exception as e:
                                    logger.warning("[%s] heartbeat hermes stoploss failed: %s", sym, e)
                            if hermes_tp_on:
                                try:
                                    tp_fn = getattr(agent.trader, "maybe_hermes_takeprofit_audit_by_mark", None)
                                    if callable(tp_fn):
                                        for _evt in tp_fn(mark_price=mp, now_ts=time.time()) or []:
                                            await agent._process_event(_evt)
                                except Exception as e:
                                    logger.warning("[%s] heartbeat hermes takeprofit failed: %s", sym, e)

                    logger.info(
                        "  [%s] ready=%s price=%.2f omega=%.4f pos=%s events=%d",
                        sym,
                        status["ready"],
                        last_price,
                        omega_display,
                        "OPEN" if status["position_open"] else "NONE",
                        len(agent.state.last_events),
                    )

                    margin_used = 0.0
                    position_sl = 0.0
                    has_protective_orders = False
                    protection_book_known = True
                    current_position_side = str(status.get("position_side", "NONE") or "NONE").upper()
                    if current_position_side == "LONG":
                        current_position_side = "BUY"
                    elif current_position_side == "SHORT":
                        current_position_side = "SELL"
                    # 优先使用交易所实际杠杆，其次使用agent动态计算的杠杆，最后使用默认值
                    agent_leverage = exchange_leverage if exchange_leverage and exchange_leverage > 0 else (agent.leverage if agent.leverage and agent.leverage > 0 else default_leverage)
                    restore_cooldown_s = float(os.environ.get("PROTECTIVE_RESTORE_COOLDOWN_S", "180") or 180)
                    last_restore_ts = float(getattr(agent, "_last_protective_restore_ts", 0.0) or 0.0)
                    if not (status["position_open"] and (position or exchange_position_open)):
                        try:
                            from engine.live.protection_slots import clear_protection_book_unknown
                            clear_protection_book_unknown(sym, state_dir=state_dir)
                        except Exception:
                            logger.exception("[%s] failed to clear protection-book streak", sym)
                    if status["position_open"] and (position or exchange_position_open):
                        position_sl = float(position.get("stop_loss", 0.0) or 0.0) if position else 0.0
                        if client and private_api_enabled:
                            try:
                                from engine.live.protection_slots import orders_for_symbol
                                open_orders = orders_for_symbol(account_open_orders, sym)
                                open_algo_orders = orders_for_symbol(account_algo_orders, sym)
                                from engine.live.protection_truth import (
                                    UNKNOWN,
                                    snapshot_from_payloads,
                                )

                                restore_side = "SELL" if current_position_side == "BUY" else "BUY"
                                logical = "LONG" if current_position_side == "BUY" else "SHORT"
                                restore_position_side = client.try_resolve_position_side(logical)
                                snap = snapshot_from_payloads(
                                    open_orders,
                                    open_algo_orders,
                                    symbol=sym,
                                    protective_filter=agent._is_stop_like_order,
                                    side=restore_side,
                                    position_side=str(restore_position_side or ""),
                                    quantity=(
                                        exchange_position_qty
                                        if exchange_position_qty and exchange_position_qty > 0
                                        else float(position.get("entry_qty", 0.0) or 0.0) if position else 0.0
                                    ),
                                    stop_price=position_sl,
                                    has_matching=agent._has_matching_stop_order,
                                )
                                if snap.state == UNKNOWN:
                                    protection_book_known = False
                                    try:
                                        from engine.live.protection_slots import (
                                            STATUS_QUERY_UNKNOWN,
                                            mark_protection_liability,
                                        )
                                        mark_protection_liability(
                                            sym,
                                            status=STATUS_QUERY_UNKNOWN,
                                            reason=str(snap.error or "protective_fetch_timeout_or_failed"),
                                            side=str(current_position_side or ""),
                                        )
                                    except Exception:
                                        pass
                                    try:
                                        from engine.live.incident_sm import note_order_unknown
                                        note_order_unknown(sym, snap.error)
                                    except Exception:
                                        pass
                                    logger.warning(
                                        "[%s] ALGO_BOOK_UNKNOWN: skip flatten/restore state=%s error=%s",
                                        sym,
                                        snap.state,
                                        snap.error,
                                    )
                                    try:
                                        from engine.live.protection_slots import escalate_unconfirmed_protection
                                        escalate_unconfirmed_protection(sym, now=now_ts, state_dir=state_dir)
                                    except Exception:
                                        logger.exception("[%s] PROTECTION_BOOK_UNKNOWN escalate failed", sym)
                                    try:
                                        agent._record_execution_event(
                                            stage="risk",
                                            event="ALGO_BOOK_UNKNOWN",
                                            reason=str(snap.error or "protective_fetch_timeout_or_failed"),
                                            side=str(current_position_side or ""),
                                        )
                                    except Exception:
                                        pass
                                else:
                                    protection_book_known = bool(snap.book_known)
                                    try:
                                        from engine.live.incident_sm import note_order_ok
                                        note_order_ok(sym)
                                    except Exception:
                                        pass
                                    protective_orders = list(snap.orders)
                                    stop_candidates = []
                                    for _order in protective_orders:
                                        stop_price = float(_order.get("stopPrice", _order.get("triggerPrice", 0.0)) or 0.0)
                                        if stop_price > 0:
                                            stop_candidates.append(stop_price)
                                    if last_price and last_price > 0:
                                        if current_position_side == "BUY":
                                            stop_candidates = [p for p in stop_candidates if p < float(last_price)]
                                        elif current_position_side == "SELL":
                                            stop_candidates = [p for p in stop_candidates if p > float(last_price)]
                                    if not restore_position_side:
                                        logger.warning(
                                            "[%s] POSITION_MODE_UNKNOWN: skip protective match/restore",
                                            sym,
                                        )
                                        protection_book_known = False
                                        try:
                                            from engine.live.protection_slots import escalate_unconfirmed_protection
                                            escalate_unconfirmed_protection(sym, now=now_ts, state_dir=state_dir)
                                        except Exception:
                                            logger.exception("[%s] PROTECTION_BOOK_UNKNOWN escalate failed", sym)
                                        try:
                                            from engine.live.incident_sm import note_order_unknown
                                            from engine.live.protection_slots import (
                                                STATUS_QUERY_UNKNOWN,
                                                mark_protection_liability,
                                            )
                                            note_order_unknown(sym, "POSITION_MODE_UNKNOWN")
                                            mark_protection_liability(
                                                sym,
                                                status=STATUS_QUERY_UNKNOWN,
                                                reason="POSITION_MODE_UNKNOWN",
                                                side=str(current_position_side or ""),
                                            )
                                        except Exception:
                                            pass
                                        from engine.live.protection_truth import protection_roles
                                        roles = protection_roles(protective_orders)
                                        has_protective_orders = bool(roles["sl"])
                                    else:
                                        try:
                                            from engine.live.protection_slots import clear_protection_book_unknown
                                            clear_protection_book_unknown(sym, state_dir=state_dir)
                                        except Exception:
                                            pass
                                        # SL presence is protection. TP missing/reject is not naked.
                                        from engine.live.protection_truth import protection_roles
                                        roles = protection_roles(protective_orders)
                                        has_protective_orders = bool(roles["sl"]) or agent._has_matching_stop_order(
                                            roles["sl"] or protective_orders,
                                            side=restore_side,
                                            position_side=restore_position_side,
                                            stop_price=position_sl,
                                            quantity=(exchange_position_qty if exchange_position_qty and exchange_position_qty > 0 else float(position.get("entry_qty", 0.0) or 0.0) if position else 0.0),
                                        )
                                    if stop_candidates:
                                        if position_sl <= 0 and current_position_side == "BUY":
                                            position_sl = min(stop_candidates)
                                        elif position_sl <= 0 and current_position_side == "SELL":
                                            position_sl = max(stop_candidates)
                            except Exception as e:
                                protection_book_known = False
                                try:
                                    from engine.live.incident_sm import note_order_unknown
                                    note_order_unknown(sym, str(e))
                                except Exception:
                                    pass
                                logger.warning("[%s] ALGO_BOOK_UNKNOWN: protective fetch raised: %s", sym, e)
                                try:
                                    from engine.live.protection_slots import escalate_unconfirmed_protection
                                    escalate_unconfirmed_protection(sym, now=now_ts, state_dir=state_dir)
                                except Exception:
                                    logger.exception("[%s] PROTECTION_BOOK_UNKNOWN escalate failed", sym)
                        if (
                            protection_book_known
                            and (not has_protective_orders)
                            and last_price
                            and last_price > 0
                            and position_sl > 0
                        ):
                            if current_position_side == "BUY" and position_sl >= float(last_price):
                                position_sl = 0.0
                            elif current_position_side == "SELL" and position_sl <= float(last_price):
                                position_sl = 0.0
                        entry_price = exchange_entry_price if exchange_entry_price and exchange_entry_price > 0 else float(position.get("entry_price", 0.0) or 0.0) if position else 0.0
                        qty = float(exchange_position_qty or 0.0) if exchange_position_open else 0.0
                        if entry_price > 0 and qty > 0:
                            notional_value = abs(entry_price * qty)
                            margin_used = notional_value / agent_leverage
                        try:
                            from engine.live.protection_slots import (
                                clear_unprotected,
                                protection_fill_ts_for_deadline,
                                unprotected_emergency_flatten,
                            )

                            cached_fill_ts = float(getattr(agent, "_last_open_fill_ts", 0.0) or 0.0)
                            local_stop_ts = float(getattr(agent, "_last_stop_placed_ts", 0.0) or 0.0)
                            inflight_open = False
                            reserved = False
                            try:
                                from engine.live.order_intent import symbol_has_inflight_open
                                inflight_open = bool(symbol_has_inflight_open(sym))
                            except Exception:
                                inflight_open = False
                            try:
                                from engine.live.position_caps import has_open_reservation
                                reserved = bool(has_open_reservation(sym))
                            except Exception:
                                reserved = False
                            flatten_u, flatten_why = unprotected_emergency_flatten(
                                symbol=sym,
                                position_open=bool(exchange_position_open),
                                has_protective=bool(has_protective_orders),
                                book_known=bool(protection_book_known),
                                cached_open_fill_ts=cached_fill_ts,
                                now=float(now_ts),
                                local_stop_ts=local_stop_ts,
                                inflight_open=inflight_open,
                                reserved=reserved,
                                locally_closed_overridden=bool(locally_closed_overridden),
                                exchange_update_ts=float(override_exchange_update_ts or 0.0),
                                close_unconfirmed=bool(getattr(agent, "_close_pos_unknown", False)),
                            )
                            fill_ts = protection_fill_ts_for_deadline(
                                cached_open_fill_ts=cached_fill_ts,
                                exchange_update_ts=float(override_exchange_update_ts or 0.0),
                                locally_closed_overridden=bool(locally_closed_overridden),
                                now=float(now_ts),
                            )
                            if flatten_why == "ALGO_BOOK_UNKNOWN":
                                logger.warning(
                                    "[%s] ALGO_BOOK_UNKNOWN: hold position, retry next heartbeat",
                                    sym,
                                )
                            try:
                                from engine.live.incident_sm import may_declare_local_flat
                                _ok, _why = may_declare_local_flat(sym)
                                if flatten_u and not _ok:
                                    logger.warning(
                                        "[%s] incident hold: skip UNPROTECTED flatten (%s)",
                                        sym,
                                        _why,
                                    )
                                    flatten_u = False
                            except Exception:
                                pass
                            if flatten_u:
                                try:
                                    from engine.live.protection_sm import may_flatten_unprotected

                                    _sm_ok, _sm_why = may_flatten_unprotected(state_dir, sym, current_position_side)
                                except Exception as _sme:
                                    _sm_ok, _sm_why = False, f"SM_ERROR:{_sme}"
                                if not _sm_ok:
                                    logger.warning(
                                        "[%s] UNPROTECTED flatten held: protection state %s (%s)",
                                        sym,
                                        _sm_why,
                                        flatten_why,
                                    )
                                    flatten_u = False
                            if (
                                protection_book_known
                                and bool(exchange_position_open or status.get("position_open"))
                                and not has_protective_orders
                            ):
                                try:
                                    from engine.position_continuity.protection_risk import record_protection_gap

                                    _lg = "LONG" if current_position_side == "BUY" else "SHORT"
                                    if current_position_side in {"BUY", "SELL"}:
                                        record_protection_gap(sym, _lg, reason="MISSING_STOP")
                                except Exception:
                                    pass
                            if flatten_why in {"OPEN_IN_PROGRESS", "CLOSE_UNCONFIRMED"}:
                                clear_unprotected(sym)
                                fill_age = (float(now_ts) - float(fill_ts)) if float(fill_ts or 0.0) > 0 else -1.0
                                logger.warning(
                                    "[%s] UNPROTECTED flatten skipped: %s inflight=%s reserved=%s fill_ts=%.3f fill_age_s=%.1f cached_fill_ts=%.3f overridden=%s",
                                    sym,
                                    flatten_why,
                                    inflight_open,
                                    reserved,
                                    float(fill_ts or 0.0),
                                    fill_age,
                                    float(cached_fill_ts or 0.0),
                                    bool(locally_closed_overridden),
                                )
                            # Recovery must precede liquidation. A manually opened
                            # position can already be past the protection deadline
                            # when the bulk account snapshot first discovers it.
                            # The old order flattened first and only attempted stop
                            # restoration below, turning custody into an immediate
                            # market close.
                            if (
                                flatten_u
                                and protection_book_known
                                and not has_protective_orders
                                and exchange_position_open is True
                                and qty > 0
                            ):
                                logical = "LONG" if current_position_side == "BUY" else "SHORT"
                                recovery_sl = float(position_sl or 0.0)
                                if recovery_sl <= 0 and entry_price > 0:
                                    try:
                                        side_obj = Side.LONG if logical == "LONG" else Side.SHORT
                                        recovery_sl = float(
                                            agent.trader.get_dynamic_stop_limit(
                                                float(entry_price),
                                                side_obj,
                                                leverage=float(agent_leverage),
                                            )
                                            or 0.0
                                        )
                                    except Exception:
                                        recovery_sl = 0.0
                                if recovery_sl > 0:
                                    try:
                                        recovered = await agent._ensure_protective_stop(
                                            position_side=logical,
                                            exchange_qty=float(qty),
                                            stop_loss=float(recovery_sl),
                                            protective_orders=protective_orders,
                                            restore_cooldown_s=0.0,
                                            force=True,
                                        )
                                    except Exception as _re:
                                        recovered = False
                                        logger.error(
                                            "[%s] UNPROTECTED stop recovery failed before flatten: %s",
                                            sym,
                                            _re,
                                        )
                                    if recovered:
                                        flatten_u = False
                                        has_protective_orders = True
                                        position_sl = float(recovery_sl)
                                        clear_unprotected(sym)
                                        logger.warning(
                                            "[%s] UNPROTECTED recovered with stop before flatten stop=%.8f",
                                            sym,
                                            recovery_sl,
                                        )
                            if flatten_u and client and private_api_enabled and qty > 0:
                                coin = str(sym or "").upper()
                                coin = coin[:-4] if coin.endswith("USDT") else coin
                                coid = f"V5U_{coin[:6]}_{int(time.time() * 1000)}"[:36]
                                fill_age = (float(now_ts) - float(fill_ts)) if float(fill_ts or 0.0) > 0 else -1.0
                                logger.warning(
                                    "[%s] UNPROTECTED flatten coid=%s why=%s fill_ts=%.3f fill_age_s=%.1f cached_fill_ts=%.3f overridden=%s",
                                    sym,
                                    coid,
                                    flatten_why,
                                    float(fill_ts or 0.0),
                                    fill_age,
                                    float(cached_fill_ts or 0.0),
                                    bool(locally_closed_overridden),
                                )
                                from engine.live.protection_sm import guarded_close

                                async def _mark_unprotected() -> None:
                                    agent._enter_unprotected(
                                        reason=flatten_why,
                                        side=str(current_position_side or ""),
                                    )

                                _usent = await guarded_close(
                                    client,
                                    state_dir,
                                    sym,
                                    current_position_side,
                                    reason=f"UNPROTECTED:{flatten_why}",
                                    coid=coid,
                                    before_send=_mark_unprotected,
                                )
                                if _usent.status in {"DEDUPED", "REFUSED"}:
                                    logger.warning("[%s] UNPROTECTED flatten skipped: %s", sym, _usent.why)
                                    continue
                                if _usent.status == "UNKNOWN":
                                    logger.error("[%s] UNPROTECTED flatten failed: %s", sym, _usent.why)
                                try:
                                    await agent._cancel_orders(context="UNPROTECTED_FLAT", scope="all")
                                except Exception as _ce:
                                    logger.warning("[%s] UNPROTECTED leftover cancel failed: %s", sym, _ce)
                                continue
                            if has_protective_orders:
                                agent._close_pos_unknown = False
                                clear_unprotected(sym)
                                try:
                                    from engine.live.protection_slots import clear_protection_liability
                                    clear_protection_liability(sym)
                                except Exception:
                                    pass
                        except Exception as _e:
                            EXCEPTION_LOG.record("main.heartbeat_unprotected", _e)
                        restore_ok = False
                        restore_why = "NO_AUTHORITATIVE_ROW"
                        try:
                            from engine.live.incident_sm import authoritative_open_for_restore
                            _amt = None
                            if exchange_position_open is True and exchange_position_qty is not None:
                                _amt = float(exchange_position_qty or 0.0)
                                if current_position_side == "SELL":
                                    _amt = -abs(_amt)
                            restore_ok, restore_why = authoritative_open_for_restore(
                                sym,
                                locally_closed=bool(
                                    float(getattr(agent, "_last_close_fill_ts", 0.0) or 0.0) > 0
                                    and float(getattr(agent, "_last_close_fill_ts", 0.0) or 0.0)
                                    >= float(getattr(agent, "_last_open_fill_ts", 0.0) or 0.0)
                                ),
                                exchange_amt=_amt,
                            )
                        except Exception:
                            restore_ok = False
                            restore_why = "RESTORE_GATE_ERROR"
                        if (
                            not restore_ok
                            and not has_protective_orders
                            and (status.get("position_open") or exchange_position_open)
                        ):
                            logger.warning(
                                "[%s] skip protective restore: %s",
                                sym,
                                restore_why,
                            )
                        if restore_ok and not has_protective_orders:
                            try:
                                from engine.live.protection_sm import may_restore_protection

                                _rs_ok, _rs_why = may_restore_protection(state_dir, sym, current_position_side)
                            except Exception as _rse:
                                _rs_ok, _rs_why = False, f"SM_ERROR:{_rse}"
                            if not _rs_ok:
                                logger.warning("[%s] protective restore held: %s", sym, _rs_why)
                                restore_ok = False
                        if (
                            client
                            and private_api_enabled
                            and restore_ok
                            and exchange_position_open is True
                            and qty > 0
                            and protection_book_known
                            and not has_protective_orders
                            and (now_ts - last_restore_ts) >= restore_cooldown_s
                        ):
                            try:
                                if position_sl <= 0 and entry_price > 0:
                                    atr = float(getattr(agent.trader, "_cur_atr", float("nan")) or float("nan"))
                                    if not math.isnan(atr) and atr > 0:
                                        side_obj = Side.LONG if current_position_side == "BUY" else Side.SHORT
                                        sd = atr * float(getattr(agent.trader, "atr_sl", 0.0) or 0.0)
                                        if sd > 0:
                                            sl_guess = (entry_price - sd) if side_obj == Side.LONG else (entry_price + sd)
                                            calibrated_sl, _, _, _ = agent.trader.calibrate_stop_loss(
                                                float(entry_price), side_obj, float(sl_guess), leverage=float(agent_leverage)
                                            )
                                            if calibrated_sl > 0:
                                                position_sl = float(calibrated_sl)
                                if position_sl <= 0 and entry_price > 0:
                                    side_obj = Side.LONG if current_position_side == "BUY" else Side.SHORT
                                    dyn_sl = agent.trader.get_dynamic_stop_limit(float(entry_price), side_obj, leverage=float(agent_leverage))
                                    if dyn_sl > 0:
                                        position_sl = float(dyn_sl)
                                if last_price and last_price > 0 and position_sl > 0:
                                    if current_position_side == "BUY" and position_sl >= float(last_price):
                                        position_sl = 0.0
                                    elif current_position_side == "SELL" and position_sl <= float(last_price):
                                        position_sl = 0.0
                                restore_side = "SELL" if current_position_side == "BUY" else "BUY"
                                logical = "LONG" if current_position_side == "BUY" else "SHORT"
                                restore_position_side = client.try_resolve_position_side(logical)
                                if not restore_position_side:
                                    logger.error(
                                        "[%s] POSITION_MODE_UNKNOWN: skip stop restore is not success — keep querying",
                                        sym,
                                    )
                                    try:
                                        agent._note_protective_skip(
                                            reason="POSITION_MODE_UNKNOWN",
                                            side=logical,
                                        )
                                    except Exception:
                                        from engine.live.protection_slots import mark_protection_restore_pending

                                        mark_protection_restore_pending(
                                            str(sym or ""),
                                            reason="POSITION_MODE_UNKNOWN",
                                        )
                                elif position_sl > 0:
                                    restore_coid = ""
                                    try:
                                        restore_coid = agent._make_client_order_id("S")
                                    except Exception:
                                        restore_coid = ""
                                    restore_order = await client.place_stop_market_order(
                                        symbol=sym,
                                        side=restore_side,
                                        quantity=qty,
                                        stop_price=position_sl,
                                        position_side=restore_position_side,
                                        client_order_id=restore_coid,
                                    )
                                    if restore_order.error and should_attempt_stop_reconcile(str(restore_order.error)):
                                        err_rs = str(restore_order.error or "")
                                        try:
                                            rec_rs = await reconcile_stop_market_after_place_error(
                                                client,
                                                sym,
                                                side=restore_side,
                                                position_side=restore_position_side,
                                                stop_price=float(position_sl),
                                                client_order_id=restore_coid,
                                                logger=logger,
                                            )
                                        except Exception as _rse:
                                            logger.warning("[%s] stop restore reconcile raised: %s", sym, _rse)
                                            rec_rs = None
                                        if rec_rs is not None and not getattr(rec_rs, "error", None):
                                            logger.warning("[%s] PROTECTIVE STOP RESTORE reconciled after error: %s", sym, err_rs[:120])
                                            restore_order = rec_rs
                                    if restore_order.error:
                                        logger.error("[%s] PROTECTIVE STOP RESTORE failed: %s", sym, restore_order.error)
                                        from engine.live.protection_sm import guarded_close

                                        _rsent = await guarded_close(
                                            client,
                                            state_dir,
                                            sym,
                                            current_position_side,
                                            reason="RESTORE_FAILED",
                                            coid=agent._make_client_order_id("C"),
                                        )
                                        if not _rsent.sent:
                                            logger.error(
                                                "[%s] Emergency close after restore failure: %s %s", sym, _rsent.status, _rsent.why
                                            )
                                    else:
                                        has_protective_orders = True
                                        agent._last_protective_restore_ts = now_ts
                                        agent._last_stop_placed_ts = now_ts
                                        logger.warning(
                                            "[%s] PROTECTIVE STOP RESTORED: id=%s side=%s qty=%.8f stop=%.8f",
                                            sym,
                                            restore_order.order_id,
                                            restore_side,
                                            qty,
                                            position_sl,
                                        )
                                else:
                                    logger.error("[%s] No stop_loss available to restore; emergency closing position", sym)
                                    from engine.live.protection_sm import guarded_close

                                    _rsent = await guarded_close(
                                        client,
                                        state_dir,
                                        sym,
                                        current_position_side,
                                        reason="RESTORE_NO_STOP",
                                        coid=agent._make_client_order_id("C"),
                                    )
                                    if not _rsent.sent:
                                        logger.error("[%s] Emergency close: %s %s", sym, _rsent.status, _rsent.why)
                            except Exception as e:
                                logger.error("[%s] PROTECTIVE STOP RESTORE exception: %s", sym, e)
                        elif (
                            client
                            and private_api_enabled
                            and exchange_position_open
                            and position_sl > 0
                            and qty > 0
                            and protection_book_known
                            and not has_protective_orders
                            and (now_ts - last_restore_ts) < restore_cooldown_s
                        ):
                            logger.warning(
                                "[%s] PROTECTIVE STOP RESTORE skipped by cooldown: remaining=%.1fs",
                                sym,
                                restore_cooldown_s - (now_ts - last_restore_ts),
                            )
                        pnl_r = 0.0
                        if exchange_upnl is not None:
                            risk_usd = abs(entry_price - position_sl) * qty if entry_price > 0 and position_sl > 0 and qty > 0 else 0.0
                            if risk_usd > 1e-12:
                                pnl_r = float(exchange_upnl) / risk_usd
                            elif margin_used > 1e-12:
                                pnl_r = float(exchange_upnl) / margin_used

                    position_side = str(status.get("position_side", "NONE") or "NONE").upper()
                    if position_side == "LONG":
                        position_side = "BUY"
                    elif position_side == "SHORT":
                        position_side = "SELL"
                    if exchange_position_open is False:
                        position_side = "NONE"
                        snap_entry = 0.0
                        snap_qty = 0.0
                    elif exchange_position_open is True:
                        snap_entry = float(exchange_entry_price or 0.0) or float(position.get("entry_price", 0.0) or 0.0)
                        snap_qty = float(exchange_position_qty) if exchange_position_qty is not None else float(position.get("entry_qty", 0.0) or 0.0)
                    else:
                        snap_entry = float(position.get("entry_price", 0.0) or 0.0) if status.get("position_open") else 0.0
                        snap_qty = float(position.get("entry_qty", 0.0) or 0.0) if status.get("position_open") else 0.0

                    consecutive_sl = 0
                    cooldown_active = False
                    enriched_v5_state = _ensure_entry_time(
                        _merge_live_position_into_state(
                            status.get("v5_state", {}),
                            exchange_position_open=exchange_position_open,
                            exchange_entry_price=exchange_entry_price,
                            exchange_position_qty=exchange_position_qty,
                            exchange_position_side=exchange_position_side,
                            exchange_update_time=exchange_update_time,
                            position_sl=position_sl,
                        ),
                        exchange_update_time,
                    )

                    snap_open = snapshot_reports_position_open(
                        local_open=bool(status.get("position_open")),
                        v5_position=position if isinstance(position, dict) else None,
                        exchange_open=exchange_position_open,
                        exchange_qty=exchange_position_qty,
                    )
                    if not snap_open:
                        snap_entry = 0.0
                        snap_qty = 0.0
                        position_side = "NONE"
                    snap = dash_state.AgentSnapshot(
                        symbol=sym,
                        ready=status["ready"],
                        bar_count=status["bar_count"],
                        price=last_price,
                        price_change_percent=price_change_pct,
                        price_change_pct=price_change_pct,
                        omega=omega_display,
                        kappa=kappa_display,
                        entity=entity,
                        atr_14=atr_14,
                        volume=volume,
                    position_open=bool(snap_open),
                        position_side=position_side,
                        position_entry=snap_entry,
                        position_qty=snap_qty,
                        position_pnl=status["position_pnl"],
                        position_sl=position_sl,
                        leverage=agent_leverage,
                        margin_used=margin_used,
                        last_signal=last_signal,
                        last_reject_reason=last_reject_reason,
                        v5_state=enriched_v5_state,
                        cooldown_active=cooldown_active,
                        consecutive_sl=consecutive_sl,
                        total_trades=int(trade_totals.get(sym, 0) or 0),
                        winning_trades=int(trade_wins.get(sym, 0) or 0),
                        timestamp=time.time(),
                    )
                    state_writer.update_agent(snap)
                except Exception as e:
                    logger.exception("[%s] Heartbeat snapshot failed: %s", sym, e)

            try:
                from engine.position_continuity.hard_event_shadow import flush_protection_risk_shadow

                flush_protection_risk_shadow(
                    state_writer=state_writer,
                    now_ts=float(now_ts),
                    account_info=cached_account_info if isinstance(cached_account_info, dict) else {},
                )
            except Exception as _e:
                EXCEPTION_LOG.record("main.heartbeat_protection_risk_shadow", _e)
            try:
                from engine.regime_trace import maybe_emit_regime_trace

                _es = getattr(state_writer._state, "event_state", None)
                _mode = str(getattr(_es, "mode", "") or "") if _es is not None else ""
                maybe_emit_regime_trace(
                    state_writer=state_writer,
                    active_symbols=list(agents.keys()),
                    event_state_mode=_mode,
                    heartbeat_seq=int(v5_heartbeat_loop._heartbeat_count),
                )
            except Exception as _e:
                EXCEPTION_LOG.record("main.flatten_exchange", _e)

            state_writer._state.agents = {
                sym: snap for sym, snap in state_writer._state.agents.items() if sym in active_symbols
            }

        except Exception as e:
            logger.exception("Heartbeat loop failed: %s", e)
        finally:
            try:
                state_writer._state.dry_run = dry_run
                state_writer.flush()
            except Exception as e:
                logger.error("State flush failed: %s", e)
            logger.info("-" * 40)
