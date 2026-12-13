"""V5 per-symbol trading agent."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

import dashboard.state as dash_state
from dashboard.state import AccountBalance, SignalRecord, StateWriter, TradeRecord, read_event_state
from dashboard.state import STATE_DIR as DASHBOARD_STATE_DIR
from engine.alpha_override import BTCDirectionManager
from engine.exception_tracker import EXCEPTION_LOG
from engine.global_risk_manager import CoinPosition, get_global_risk_manager
from engine.order_reconcile import (
    reconcile_market_close_order,
    reconcile_market_open_order,
    reconcile_reduce_market_order,
    reconcile_stop_market_after_place_error,
    should_attempt_close_reconcile,
    should_attempt_open_reconcile,
    should_attempt_reduce_reconcile,
    should_attempt_stop_reconcile,
)
from engine.trader import Bar, EventType, OpenPosition, V4LiveTrader, Side, TradeEvent
from exchange.kline_parse import kline_base_volume

from engine.live.constants import (
    DEFAULT_LEVERAGE,
    DISABLE_NEW_OPENS,
    DISABLE_TRADECHAIN_RISK,
    DAILY_LOSS_LIMIT_PCT,
    LIVE_ENABLE_GRM,
    LIVE_GRM_LEVERAGE_CAP,
    LIVE_GRM_NOTIONAL_CAP_USD,
    MAX_CONCURRENT_POSITIONS,
    PURE_EXECUTOR_MODE,
    ROOT,
    STRATEGY_PARITY_MODE,
    _ROOT,
    _disable_new_opens_symbols,
)
from engine.live.bootstrap import _get_strategy_paths_cached
from engine.live.helpers import (
    _backfill_trade_history_from_exchange,
    _check_daily_loss_breaker,
    _compose_parity_invalid_reason,
    _count_open_positions,
    _count_directional_positions,
    _ensure_entry_time,
    _evt_side_value,
    _fee_usd_for_order,
    _fee_usd_for_roundtrip,
    _fee_usd_from_user_trades,
    _load_open_allow_symbols,
    _maybe_trigger_position_reconcile_cooldown,
    _maybe_trigger_sync_cooldown,
    _merge_live_position_into_state,
    compute_pnl_usd,
    first_positive_qty,
    is_close_like_order,
    is_implausible_hist_sync_fill,
    is_max_stop_limit_error,
    live_position_risk_pct,
    leverage_meets_open_min,
    resolve_open_leverage,
    resolve_signal_tier,
)

if TYPE_CHECKING:
    from exchange.binance_client import BinanceClient

logger = logging.getLogger(__name__)

@dataclass
class V5AgentState:
    """State for a single V5 trading agent."""
    symbol: str
    trader: V4LiveTrader
    position_open: bool = False
    entry_price: float = 0.0
    entry_omega: float = 0.0
    unrealized_pnl: float = 0.0
    last_price: float = 0.0
    prev_price: float = 0.0  # Previous price for calculating change
    price_change_percent: float = 0.0  # Price change percentage
    last_events: list[dict] = None

    def __post_init__(self):
        if self.last_events is None:
            self.last_events = []


class V5TradingAgent:
    """V5 trading agent for a single symbol."""

    def __init__(
        self,
        symbol: str,
        trader: V4LiveTrader,
        binance_client: BinanceClient,
        dry_run: bool = True,
        leverage: int = DEFAULT_LEVERAGE,
        max_notional_usd: float = 0.0,
        risk_usd: float = 20.0,
        state_writer: Optional[StateWriter] = None,
        orphan_only: bool = False,
    ) -> None:
        self.symbol = symbol
        self.trader = trader
        self.client = binance_client
        self.dry_run = dry_run
        try:
            self.leverage = max(1, int(leverage or DEFAULT_LEVERAGE))
        except Exception:
            self.leverage = int(DEFAULT_LEVERAGE)
        self._configured_leverage = int(self.leverage)
        self.max_notional_usd = max_notional_usd
        self.risk_usd = risk_usd
        self.state_writer = state_writer
        self.orphan_only = bool(orphan_only)
        try:
            state_dir = getattr(state_writer, "_dir", None)
            if state_dir and not getattr(trader, "_state_dir", None):
                trader._state_dir = state_dir
        except Exception:
            pass
        from engine.trend_continuation_engine import TrendContinuationEngine
        self._trend_cont = TrendContinuationEngine()
        self._trend_cont_search_shadow = TrendContinuationEngine()
        self._fast_search_stage_keys: dict[str, str] = {}
        self._last_trend_stage_key = ""
        self._live_closed_bars = 0
        self._bind_router_hook()
        self.state = V5AgentState(
            symbol=symbol,
            trader=trader,
        )
        self._logger = logging.getLogger(f"v5agent.{symbol}")
        self._historical_loaded = False
        self._market_data_stale: bool = False
        self._init_klines_3m: list[dict[str, Any]] = []
        self._init_klines_4h: list[dict[str, Any]] = []
        self.event_mode = "NORMAL"
        self._kline_lock: asyncio.Lock = asyncio.Lock()
        self._ws_last_msg_ts: float = 0.0
        self._last_closed_kline_start_ms: int = 0
        self._last_fallback_poll_ts: float = 0.0
        self._exchange_desync_miss_count: int = 0
        self._last_open_fill_ts: float = 0.0
        self._last_close_fill_ts: float = 0.0
        self._last_open_fill_price: float = 0.0
        self._last_open_fill_qty: float = 0.0
        self._close_pos_unknown: bool = False
        self._last_filter_reject_ts: float = 0.0
        self._last_filter_reject_reason: str = ""
        self._last_open_order_id: int = 0
        self._last_open_client_order_id: str = ""
        self._last_close_order_id: int = 0
        self._last_close_client_order_id: str = ""
        self._kline_interval_ms: int = 180_000
        self._ws_dup_count: int = 0
        self._ws_late_count: int = 0
        self._ws_gap_count: int = 0
        self._ws_gap_bars_total: int = 0
        self._ws_last_closed_close_time_ms: int = 0
        self._ws_last_gap_bars: int = 0
        self._ws_last_gap_from_ms: int = 0
        self._ws_last_gap_to_ms: int = 0
        self._ws_last_anomaly_ts: float = 0.0
        self._ws_recent_closed: deque[dict[str, Any]] = deque(maxlen=200)
        self._cfg_path: str = str(getattr(trader, "_config_path", "") or "")
        self._cfg_sha1: str = str(getattr(trader, "_config_sha1", "") or "")
        self._live_feed_record_path: Optional[Path] = None
        self._entry_audit_async_id: str = ""
        self._entry_audit_async_pos_id: str = ""
        self._entry_audit_async_side: str = ""
        self._entry_audit_async_omega: float = 0.0
        rec_dir = str(os.environ.get("V5_LIVE_FEED_RECORD_DIR", "") or "").strip()
        if rec_dir:
            rp = Path(rec_dir)
            if not rp.is_absolute():
                rp = _ROOT / rp
            p = rp / "bars" / f"{self.symbol}.jsonl"
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                self._live_feed_record_path = p
            except Exception:
                self._live_feed_record_path = None

    async def _recover_after_on_bar_exception(self, bar: Any | None = None) -> None:
        """Keep exchange protection after on_bar throws. Do not drop later exit duty.

        The failed bar is stored so the next tick can still evaluate that bar's
        high/low against the stop. Skipping replay of OPEN events is not a
        license to skip CLOSE/REDUCE forever.
        """
        self._on_bar_exception_ts = time.time()
        if bar is not None:
            self._exit_duty_bar = bar
        self._exit_duty_held = True
        pos = getattr(self.trader, "_position", None)
        if pos is None:
            return
        try:
            sl = float(getattr(pos, "stop_loss", 0.0) or 0.0)
            qty = float(getattr(pos, "position_qty", 0.0) or 0.0)
        except (TypeError, ValueError):
            return
        if sl <= 0 or qty <= 0:
            return
        logical = "LONG" if getattr(pos, "side", None) == Side.LONG else "SHORT"
        restored = await self._ensure_protective_stop(
            position_side=logical,
            exchange_qty=qty,
            stop_loss=sl,
            force=True,
        )
        if not restored:
            self._note_protective_skip(reason="ON_BAR_RECOVER_STOP_UNCONFIRMED", side=logical)
        missed = bar if bar is not None else getattr(self, "_exit_duty_bar", None)
        if missed is None:
            return
        try:
            extra = self.trader._manage_position(missed)
            if extra:
                self._exit_duty_held = False
                self._exit_duty_bar = None
        except Exception as _me:
            EXCEPTION_LOG.record("main.exit_duty_replay", _me)

    def _map_open_reject_to_execution_event(self, reason: str) -> tuple[str, str]:
        head = (reason or "").split("|")[0].strip()
        h = head
        order_prefixes = (
            "OrderFailed:",
            "SetLeverageFailed:",
            "StopLossPlacementFailed:",
            "StopLossPlacementException:",
            "InvalidEntryPrice:",
            "StopDistanceTooSmall:",
            "MinNotionalTooHigh:",
            "QuantityInvalid:",
            "ReverseCloseFailed:",
            "ReverseCloseNoPosition",
            "ExchangePositionCheckFailed:",
        )
        if any(h.startswith(p) for p in order_prefixes):
            return "order", "ORDER_FAILED"
        return "gate", "GATE_BLOCKED"

    def _record_execution_event(
        self,
        *,
        stage: str,
        event: str,
        reason: str = "",
        side: str = "",
        client_order_id: str = "",
        order_id: int = 0,
        position_lifecycle_id: str = "",
        fill_price: float = 0.0,
        fill_qty: float = 0.0,
        bar_ts_ms: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        if not self.state_writer:
            return
        try:
            _bt = int(bar_ts_ms) if bar_ts_ms is not None else int(getattr(self, "_last_closed_kline_start_ms", 0) or 0)
            rec: dict[str, Any] = {
                "ts": time.time(),
                "stage": str(stage or ""),
                "event": str(event or ""),
                "symbol": str(self.symbol or ""),
                "side": str(side or ""),
                "reason": str(reason or "")[:4000],
                "client_order_id": str(client_order_id or "")[:128],
                "order_id": int(order_id or 0),
                "position_lifecycle_id": str(position_lifecycle_id or "")[:128],
            }
            if _bt > 0:
                rec["bar_ts_ms"] = int(_bt)
            if float(fill_price or 0.0) != 0.0:
                rec["fill_price"] = float(fill_price)
            if float(fill_qty or 0.0) != 0.0:
                rec["fill_qty"] = float(fill_qty)
            if isinstance(payload, dict) and payload:
                rec["payload"] = payload
            self.state_writer.record_execution_event(rec)
        except Exception as _e:
            EXCEPTION_LOG.record("main.record_execution_event", _e)

    def _enter_unprotected(
        self,
        *,
        reason: str,
        side: str = "",
        client_order_id: str = "",
        order_id: int = 0,
        position_lifecycle_id: str = "",
    ) -> None:
        from engine.live.protection_slots import mark_unprotected

        fill_ts = float(getattr(self, "_last_open_fill_ts", 0.0) or 0.0)
        rec = mark_unprotected(str(self.symbol or ""), reason=reason, fill_ts=fill_ts)
        self._record_execution_event(
            stage="risk",
            event="UNPROTECTED",
            reason=str(reason or rec.get("reason") or ""),
            side=side,
            client_order_id=client_order_id,
            order_id=int(order_id or 0),
            position_lifecycle_id=position_lifecycle_id,
            payload={"fill_ts": fill_ts},
        )

    async def _assess_stop_reject(self, *, side: str, stop: float, error: str) -> str:
        """-2021: re-read the position and the stop's own price source before any exit."""
        from engine.live.protection_sm import assess_stop_reject, exit_in_flight

        sd = "LONG" if str(side or "").upper() in {"LONG", "BUY"} else "SHORT"
        qty: float | None = None
        mark = 0.0
        try:
            rows = await self.client.get_positions([str(self.symbol or "")])
            qty = 0.0
            for p in rows or []:
                amt = float(p.get("positionAmt", 0.0) or 0.0)
                ps = str(p.get("positionSide") or "BOTH").upper()
                if amt == 0.0:
                    continue
                if (ps in {"LONG", "SHORT"} and ps == sd) or (ps == "BOTH" and (amt > 0) == (sd == "LONG")):
                    qty = abs(amt)
                    mark = float(p.get("markPrice", 0.0) or 0.0)
        except Exception:
            qty = None
        try:
            last = float(await self.client.get_ticker_price(self.symbol) or 0.0)
        except Exception:
            last = 0.0
        sm_dir = Path(getattr(self.state_writer, "_dir", DASHBOARD_STATE_DIR))
        action, why = assess_stop_reject(
            side=sd,
            stop=float(stop or 0.0),
            working_type="CONTRACT_PRICE",
            last_price=last,
            mark_price=mark,
            position_qty=qty,
            exit_inflight=bool(exit_in_flight(sm_dir, str(self.symbol or ""), sd)),
        )
        self._record_execution_event(
            stage="risk",
            event="STOP_REJECT_ASSESSED",
            reason=f"action={action}|{why}|err={str(error or '')[:120]}",
            side=sd,
        )
        if action == "EXIT":
            await self._emergency_close_with_evidence(context=f"STOP_REJECT_CROSSED:{why}", side=sd)
        return action

    async def _guarded_close(
        self,
        *,
        side: str,
        reason: str,
        coid: str = "",
        symbol: str = "",
        ratio: float | None = None,
        before_send: Any = None,
    ) -> Any:
        from engine.live.protection_sm import guarded_close

        sym = str(symbol or self.symbol or "").upper()
        sent = await guarded_close(
            self.client,
            Path(getattr(self.state_writer, "_dir", DASHBOARD_STATE_DIR)),
            sym,
            side,
            reason=reason,
            coid=coid,
            ratio=ratio,
            before_send=before_send,
        )
        if sent.status not in {"SENT", "DONE"}:
            self._record_execution_event(
                stage="close",
                event=f"EXIT_{sent.status}",
                reason=f"{reason}|{sent.why}"[:240],
                side=sent.side or str(side or ""),
                client_order_id=sent.coid,
            )
        return sent

    async def _protective_snapshot_or_none(self, context: str) -> list[dict[str, Any]] | None:
        try:
            return list(await self._get_protective_orders())
        except Exception as e:
            self._logger.warning("[%s] %s: stop book unknown, nothing will be retired: %s", self.symbol, context, e)
            return None

    async def _retire_after_ack(
        self,
        kept: list[dict[str, Any]] | None,
        new_order: Any,
        new_coid: str,
        *,
        context: str,
        keep_take_profit: bool = False,
    ) -> None:
        if not kept:
            return
        from engine.live.exec_safety import stops_to_retire_after_ack

        for old in stops_to_retire_after_ack(
            kept,
            new_order_id=int(getattr(new_order, "order_id", 0) or 0),
            new_client_id=str(new_coid or ""),
            keep_take_profit=keep_take_profit,
        ):
            await self._cancel_one_protective(old, context=f"{context}_RETIRE")

    async def _reduce_sl_failed(self, kept: list[dict[str, Any]] | None, *, side: str, why: str) -> None:
        if kept:
            self._logger.error(
                "[%s] %s: remainder stop not placed; %d previous stops kept on the book", self.symbol, why, len(kept)
            )
            return
        self._logger.error("[%s] CRITICAL %s: remainder has no known stop. Closing.", self.symbol, why)
        try:
            await self._emergency_close_with_evidence(context=why, side=side)
        except Exception as _ce:
            self._logger.error("[%s] Emergency close failed after %s: %s", self.symbol, why, _ce)

    async def _emergency_close_with_evidence(self, *, context: str, side: str) -> bool:
        """Flatten local state only after exchange-side close evidence."""
        from engine.live.exec_safety import close_result_is_filled

        sent = await self._guarded_close(side=side, reason=str(context or "")[:160], coid=self._make_client_order_id("C"))
        close_coid = sent.coid
        if sent.status in {"DEDUPED", "REFUSED"}:
            self._logger.warning("[%s] Emergency close not sent (%s): %s", self.symbol, context, sent.why)
            self._record_execution_event(
                stage="risk",
                event="EMERGENCY_CLOSE_DEDUPED",
                reason=f"{context}|{sent.why}"[:240],
                side=side,
            )
            return False
        result = sent.result
        if sent.status == "UNKNOWN":
            self._logger.error("[%s] Emergency close failed after %s: %s", self.symbol, context, sent.why)

        close_confirmed = close_result_is_filled(result)
        if not close_confirmed:
            try:
                reconciled = await reconcile_market_close_order(
                    self.client,
                    self.symbol,
                    client_order_id=close_coid,
                    logger=self._logger,
                )
            except Exception as exc:
                self._logger.error("[%s] Emergency close reconcile failed after %s: %s", self.symbol, context, exc)
                reconciled = None
            close_confirmed = bool(
                reconciled is not None
                and not getattr(reconciled, "error", None)
                and str(getattr(reconciled, "status", "") or "").upper() == "FILLED"
            )

        from engine.live.exec_safety import flatten_if_exchange_flat

        flat, why = await flatten_if_exchange_flat(self.client, self, self.symbol)
        if flat:
            self.state.position_open = False
            self._record_execution_event(
                stage="close",
                event="EMERGENCY_CLOSE_CONFIRMED",
                reason=str(context or "protection_failure"),
                side=side,
                client_order_id=close_coid,
                position_lifecycle_id=str(getattr(self, "_last_open_client_order_id", "") or ""),
            )
            return True

        self._record_execution_event(
            stage="risk",
            event="EMERGENCY_CLOSE_UNKNOWN",
            reason=f"{context}|{why if why else 'close_not_filled'}"[:240],
            side=side,
            client_order_id=close_coid,
            position_lifecycle_id=str(getattr(self, "_last_open_client_order_id", "") or ""),
        )
        return False

    def _note_protective_skip(self, *, reason: str, side: str = "") -> dict[str, Any]:
        """UNKNOWN skip is an alarm + restore-pending record, never a success."""
        from engine.live.protection_slots import mark_protection_restore_pending

        rec = mark_protection_restore_pending(str(self.symbol or ""), reason=reason)
        self._protection_restore_pending = True
        self._logger.error(
            "[%s] PROTECTION_RESTORE_PENDING: %s — keep querying, do not treat skip as success",
            self.symbol,
            reason,
        )
        self._record_execution_event(
            stage="risk",
            event="PROTECTION_RESTORE_PENDING",
            reason=str(reason or rec.get("reason") or ""),
            side=side,
            payload={"status": "RESTORE_PENDING"},
        )
        return rec

    def _clear_protective_skip(self) -> None:
        from engine.live.protection_slots import clear_protection_restore_pending

        clear_protection_restore_pending(str(self.symbol or ""))
        self._protection_restore_pending = False

    def _persist_fn(self, *, evt_side: str = "", coid: str = ""):
        def _persist(**kwargs):
            self._record_execution_event(
                stage=str(kwargs.get("stage") or ""),
                event=str(kwargs.get("event") or ""),
                reason=str(kwargs.get("reason") or ""),
                side=str(kwargs.get("side") or evt_side),
                client_order_id=str(kwargs.get("client_order_id") or coid or getattr(self, "_last_open_client_order_id", "") or ""),
                position_lifecycle_id=str(kwargs.get("client_order_id") or coid or getattr(self, "_last_open_client_order_id", "") or ""),
            )
        return _persist

    def _persist_open_intent(self, evt: TradeEvent, *, evt_side: str) -> str:
        """PERMISSION -> INTENT_CREATED only. No SUBMIT_ATTEMPT. No network."""
        from engine.live.exec_submit import bound_open_client_order_id, persist_intent_before_network
        from engine.live.order_intent import (
            get_store,
            permission_snapshot_version,
            snapshot_trade_event,
        )
        sid = str(getattr(self.trader, "_pending_signal_id", "") or "").strip()
        if not sid:
            ev = getattr(evt, "event", None)
            ev_s = str(getattr(ev, "value", ev) or "").strip()
            if ev_s.startswith("EventType."):
                ev_s = ev_s.split(".", 1)[-1]
            sid = (
                str(getattr(evt, "trend_event_id", "") or "").strip()
                or f"{self.symbol}|{str(getattr(evt, 'engine_source', '') or 'OPEN')}|{ev_s or 'open'}"
            )
            try:
                self.trader._pending_signal_id = sid
            except Exception:
                pass
        state_dir = Path(getattr(self.state_writer, "_dir", DASHBOARD_STATE_DIR))
        store = get_store(state_dir)
        same_signal = store.get_by_signal(sid) if sid else None
        origin_engine = str(getattr(evt, "engine_source", "") or "MR") or "MR"
        coid = (
            str(getattr(same_signal, "client_order_id", "") or "").strip()
            or bound_open_client_order_id(sid, origin_engine)
            or self._make_client_order_id("O")
        )
        self._last_open_client_order_id = coid
        try:
            from engine.live.confirm_queue import claim_confirmed, load_items, mark_status, worker_id
            queued = bool(sid) and any(str(it.get("signal_id") or "") == sid for it in load_items())
            if queued:
                claimed = claim_confirmed(sid, intent_id=coid, client_order_id=coid, worker=worker_id())
                if claimed is None:
                    raise RuntimeError(f"CONFIRM_CLAIM_DENIED:{sid}")
                mark_status(sid, "INTENT_CREATED", intent_id=coid, client_order_id=coid)
                try:
                    self.trader._pending_stage = "INTENT_CREATED"
                    self.trader._pending_intent_id = coid
                    self.trader._pending_client_order_id = coid
                except Exception:
                    pass
        except Exception as _e:
            if "CONFIRM_CLAIM_DENIED" in str(_e):
                raise
            EXCEPTION_LOG.record("main.confirm_queue_claim", _e)
        persist_intent_before_network(
            self._persist_fn(evt_side=evt_side, coid=coid),
            signal_id=sid or str(getattr(evt, "event", "") or "open"),
            side=str(evt_side or ""),
            symbol=str(self.symbol or ""),
            client_order_id=coid,
        )
        qty = 0.0
        try:
            qty = float(getattr(evt, "quantity", 0.0) or 0.0)
        except Exception:
            qty = 0.0
        if qty <= 0:
            try:
                qty = float(getattr(getattr(self.trader, "_position", None), "position_qty", 0.0) or 0.0)
            except Exception:
                qty = 0.0
        snap_ver = ""
        try:
            from engine.orthogonal.runtime import last_permission
            perm = last_permission(str(self.symbol or "")) or getattr(self, "_last_orthogonal_perm", None)
            snap_ver = str(getattr(perm, "state_snapshot_version", "") or "")
        except Exception:
            snap_ver = ""
        if not snap_ver:
            snap_ver = permission_snapshot_version(
                bar_ts_ms=int(getattr(self, "_last_closed_kline_start_ms", 0) or 0),
                permit_reason="OK",
            )
        store = get_store(state_dir, persist=self._persist_fn(evt_side=evt_side, coid=coid))
        created = store.create(
            signal_id=sid or str(getattr(getattr(evt, "event", None), "value", getattr(evt, "event", "")) or "open"),
            client_order_id=coid,
            symbol=str(self.symbol or ""),
            side=str(evt_side or ""),
            quantity=float(qty or 0.0),
            origin_engine=origin_engine,
            entry_mode=str(getattr(evt, "entry_mode", "") or ""),
            permission_snapshot_version=snap_ver,
            evt_snapshot=snapshot_trade_event(evt, evt_side=evt_side),
            emit_event=False,
        )
        if created is not None and str(getattr(created, "client_order_id", "") or "").strip():
            coid = str(created.client_order_id).strip()
            self._last_open_client_order_id = coid
        try:
            from engine.live.position_caps import reserve_open_slot
            reserve_open_slot(str(self.symbol or ""), str(evt_side or ""), ttl_s=600.0)
        except Exception as _e:
            EXCEPTION_LOG.record("main.refresh_reservation_ttl", _e)
        self._open_intent_persisted = True
        self._open_intent_coid = coid
        return coid

    def _mark_submit_attempt(self, *, evt_side: str, coid: str, signal_id: str = "") -> str:
        from engine.live.exec_submit import mark_submit_attempt
        from engine.live.order_intent import get_store
        mark_submit_attempt(
            self._persist_fn(evt_side=evt_side, coid=coid),
            signal_id=signal_id,
            side=str(evt_side or ""),
            symbol=str(self.symbol or ""),
            client_order_id=coid,
        )
        try:
            state_dir = Path(getattr(self.state_writer, "_dir", DASHBOARD_STATE_DIR))
            store = get_store(state_dir, persist=self._persist_fn(evt_side=evt_side, coid=coid))
            store.mark_submit_attempt(client_order_id=coid, emit_event=False)
            try:
                from engine.live.confirm_queue import mark_status
                mark_status(
                    str(signal_id or getattr(self.trader, "_pending_signal_id", "") or ""),
                    "SUBMITTING",
                    client_order_id=str(coid or ""),
                )
            except Exception:
                pass
        except Exception as _e:
            EXCEPTION_LOG.record("main.mark_submit_attempt_store", _e)
        return coid

    def _record_open_signal(self, evt: TradeEvent, action: str, reason: str, *, order_id: int = 0, client_order_id: str = "") -> None:
        if not self.state_writer:
            return
        from dashboard.state import SignalRecord
        omega = getattr(evt, "omega", None)
        if omega is None:
            omega = getattr(self.trader, "_cur_omega", 0.0)
        signal = SignalRecord(
            timestamp=time.time(),
            symbol=self.symbol,
            signal_type=(
                "V5_TREND" if str(getattr(evt, "engine_source", "") or "").upper() == "TREND"
                else ("V5_ROUTER" if str(action or "").lower() == "rejected" and "RegimeRouter" in str(reason or "")
                      else "V5")
            ),
            side=str(getattr(evt.side, "value", evt.side) or ""),
            order_id=int(order_id or 0),
            client_order_id=str(client_order_id or ""),
            omega=float(omega or 0.0),
            entry_price=float(getattr(evt, "entry_price", 0.0) or 0.0),
            action=action,
            reject_reason=self._router_tag(
                str(reason or ""),
                engine_source=str(getattr(evt, "engine_source", "") or "") or (
                    "ROUTER" if "RegimeRouter" in str(reason or "") else "MR"
                ),
            ),
            signal_tier=getattr(self.trader, "signal_tier", ""),
        )
        self.state_writer.record_signal(signal)
        self.state_writer.flush()
        if str(action or "").lower() == "rejected":
            stg, evn = self._map_open_reject_to_execution_event(str(reason or ""))
            self._record_execution_event(
                stage=stg,
                event=evn,
                reason=str(reason or ""),
                side=str(getattr(evt.side, "value", evt.side) or ""),
                client_order_id=str(client_order_id or ""),
                order_id=int(order_id or 0),
                position_lifecycle_id=str(client_order_id or "").strip(),
            )
            try:
                self.state_writer.flush()
            except Exception as _e:
                EXCEPTION_LOG.record("main.record_open_signal_flush", _e)

    def _maybe_reload_trader_from_state(self) -> None:
        try:
            state_dir_env = str(os.environ.get("V5_STATE_DIR", "") or "").strip()
            state_dir = Path(state_dir_env).resolve() if state_dir_env else (_ROOT / "state_live").resolve()
        except Exception:
            state_dir = (_ROOT / "state_live").resolve()
        sp = _get_strategy_paths_cached(state_dir)
        if not sp:
            return
        sym = str(self.symbol or "").upper().strip()
        desired = str(sp.get(sym) or "").strip()
        if not desired:
            return
        p = Path(desired)
        if not p.is_absolute():
            p = _ROOT / p
        try:
            desired_path = str(p.resolve())
        except Exception:
            desired_path = str(p)
        cur_path = str(self._cfg_path or "")
        if desired_path and cur_path and desired_path == cur_path:
            return
        if bool(getattr(self.trader, "has_position", False)):
            return
        coin = str(getattr(self.trader, "coin", "") or "").upper().strip()
        if not coin:
            return
        try:
            raw = p.read_bytes()
            new_trader = V4LiveTrader.from_config(str(p), coin=coin)
            try:
                new_trader.audit_source = "live"
            except Exception:
                setattr(new_trader, "audit_source", "live")
            try:
                setattr(new_trader, "_config_path", str(p))
                setattr(new_trader, "_config_sha1", hashlib.sha1(raw).hexdigest())
            except Exception as _e:
                EXCEPTION_LOG.record("main.reload_trader_config_sha1", _e)
        except Exception as e:
            try:
                self._logger.warning("[%s] StrategyPaths reload failed: %s", self.symbol, e)
            except Exception as _e:
                EXCEPTION_LOG.record("main.reload_trader_logger", _e)
            return
        try:
            lim = self._history_kline_limit()
            init_kl = list(self._init_klines_3m or [])[-lim:]
            if init_kl:
                new_trader._bar_idx = 0
                native_4h = list(self._init_klines_4h or [])
                if native_4h:
                    last_3m_ts = int(
                        init_kl[-1].get("timestamp", init_kl[-1].get("t", 0)) or 0
                    )
                    new_trader._htf.seed_from_native_4h(
                        native_4h,
                        completed_through_ms=last_3m_ts + 180_000,
                    )
                for kk in init_kl:
                    bar = self._kline_to_bar(dict(kk))
                    self._warmup_feed_indicator_bar(new_trader, bar, feed_btc=True)
        except Exception as _e:
            EXCEPTION_LOG.record("main.reload_trader_outer", _e)
        try:
            new_trader.copy_pending_from(self.trader)
        except Exception as _e:
            EXCEPTION_LOG.record("main.reload_trader_copy_pending", _e)
        self.trader = new_trader
        self.state.trader = new_trader
        self._cfg_path = str(getattr(new_trader, "_config_path", "") or "")
        self._cfg_sha1 = str(getattr(new_trader, "_config_sha1", "") or "")
        try:
            self._logger.warning("[%s] StrategyPaths reloaded: %s", self.symbol, self._cfg_path)
        except Exception as _e:
            EXCEPTION_LOG.record("main.reload_trader_reloaded_log", _e)

    def _clear_open_fill_mark(self) -> None:
        """A close must not leave the previous open's timestamp for the next fill."""
        self._last_open_fill_ts = 0.0
        self._last_open_fill_price = 0.0
        self._last_open_fill_qty = 0.0

    def _make_client_order_id(self, kind: str) -> str:
        sym = str(self.symbol or "").upper()
        coin = sym[:-4] if sym.endswith("USDT") else sym
        coin = coin[:6]
        ms = int(getattr(self, "_last_closed_kline_start_ms", 0) or 0)
        if ms <= 0:
            ms = int(time.time() * 1000)
        seq = int(getattr(self, "_coid_seq", 0) or 0) + 1
        if seq >= 10000:
            seq = 1
        self._coid_seq = seq
        base = f"V5{str(kind or 'X').upper()[:1]}_{coin}_{ms}_{seq:04d}"
        return base[:36]

    def _admit_sized_risk(
        self,
        evt: Any,
        *,
        evt_side: str,
        engine: str,
        planned_risk: float,
        quantity: float,
        state_dir: Path,
        entry: float = 0.0,
        stop: float = 0.0,
        allowed: float = 0.0,
    ) -> bool:
        """Final-qty risk: atomic portfolio check + durable reservation, every engine."""
        from engine.live.portfolio_risk_budget import admit_new_risk

        coid = str(getattr(self, "_open_intent_coid", "") or getattr(self, "_last_open_client_order_id", "") or "")
        key = coid or f"PENDING|{str(self.symbol or '').upper()}|{evt_side}|{int(time.time() * 1000)}"
        src = str(getattr(evt, "entry_mode", "") or "").upper().strip()
        eng = "FAST_PROBE" if src == "FAST_PROBE" else str(engine or "MR").upper()
        ok, why, view = admit_new_risk(
            key=key,
            symbol=str(self.symbol or ""),
            side=str(evt_side or ""),
            engine=eng,
            planned_risk=float(planned_risk),
            state_writer=self.state_writer,
            state_dir=state_dir,
            qty=float(quantity),
            entry=float(entry),
            stop=float(stop),
            allowed=float(allowed),
        )
        if not ok:
            self._logger.warning("[%s] BLOCKED risk budget: %s", self.symbol, why)
            self._record_open_signal(evt, "rejected", why)
            self.trader.abort_open()
            return False
        self._risk_key = key
        self._logger.info(
            "[%s] Risk reserved: key=%s engine=%s planned=$%.4f %s",
            self.symbol,
            key,
            eng,
            float(planned_risk),
            view.summary(),
        )
        try:
            from engine.live.order_intent import get_store
            from engine.live.position_caps import set_reservation_risk

            set_reservation_risk(str(self.symbol or ""), float(planned_risk))
            if coid:
                store = get_store(state_dir)
                found = store.get_by_coid(coid)
                if found is not None:
                    store.update(found.intent_id, quantity=float(quantity), risk_usd=float(planned_risk))
        except Exception as _e:
            EXCEPTION_LOG.record("open.risk_writeback", _e)
        return True

    _symbol_max_qty_cache: dict[str, float] = {}

    async def _get_symbol_max_qty(self, symbol: str) -> float:
        """查询交易对最大下单量 (带进程级缓存, 避免 -4005)."""
        sym = str(symbol or "").upper()
        cached = V5TradingAgent._symbol_max_qty_cache.get(sym)
        if cached is not None:
            return cached
        try:
            async with self.client._session.get(
                f"{self.client._base_url}/fapi/v1/exchangeInfo?symbol={sym}", timeout=10
            ) as r:
                d = await r.json()
                for s in d.get("symbols", []):
                    if s.get("symbol") == sym:
                        for f in s.get("filters", []):
                            if f.get("filterType") == "MARKET_LOT_SIZE":
                                mq = float(f.get("maxQty", 0) or 0)
                                V5TradingAgent._symbol_max_qty_cache[sym] = mq
                                return mq
        except Exception as _e:
            EXCEPTION_LOG.record("main.get_symbol_max_qty", _e)
        V5TradingAgent._symbol_max_qty_cache[sym] = 0.0
        return 0.0

    @staticmethod
    def _normalize_position_side(raw_side: Any, *, close_side: str = "") -> str:
        """Map local/exchange labels to TradeRecord position side: BUY=long, SELL=short.

        Never confuse closing fill side with position side. Closing a SHORT is BUY.
        """
        s = str(raw_side or "").upper().strip()
        if s in {"LONG", "BUY"}:
            return "BUY"
        if s in {"SHORT", "SELL"}:
            return "SELL"
        cs = str(close_side or "").upper().strip()
        if cs == "BUY":
            return "SELL"
        if cs == "SELL":
            return "BUY"
        return ""

    async def _record_sync_trade(self, outcome: str, local_position: dict[str, Any], exit_price: float) -> None:
        """Record a synthetic trade when reconnect sync infers an offline exit."""
        if not self.state_writer:
            return
        from dashboard.state import TradeRecord

        # Position side (BUY=long / SELL=short). Keep separate from close fill side.
        position_side = self._normalize_position_side(local_position.get("side", ""))
        close_fill_side = ""
        entry_price = float(local_position.get("entry_price", self.state.entry_price) or self.state.entry_price or 0.0)
        quantity = first_positive_qty(
            local_position.get("entry_qty"),
            local_position.get("position_qty"),
            getattr(self, "_last_open_fill_qty", 0.0),
            getattr(self, "_last_order_qty", 0.0),
        )
        pnl_usd = 0.0
        fee_usd = 0.0
        closed_at = time.time()
        opened_at = max(closed_at - 60.0, 0.0)
        # Prefer real open time from local position / BOOT metadata when present
        try:
            et = float(local_position.get("entry_time", 0.0) or 0.0)
            if et > 1_000_000_000_000:
                et = et / 1000.0
            if et > 0:
                opened_at = et
        except Exception:
            pass
        signal_suffix = int(closed_at)
        signal_type = "V5_SYNC_PRICE_FALLBACK"
        order_id = 0
        client_order_id = ""
        open_client_order_id = str(local_position.get("open_client_order_id", "") or "").strip()
        if not open_client_order_id:
            open_client_order_id = str(getattr(self, "_last_open_client_order_id", "") or "").strip()
        if open_client_order_id:
            try:
                for s in reversed(self.state_writer._state.signals):
                    if str(getattr(s, "signal_type", "") or "").upper() != "V5":
                        continue
                    if str(getattr(s, "action", "") or "").lower() != "executed":
                        continue
                    if str(getattr(s, "symbol", "") or "").upper() != str(self.symbol or "").upper():
                        continue
                    if str(getattr(s, "client_order_id", "") or "").strip() == open_client_order_id:
                        opened_at = float(getattr(s, "timestamp", 0.0) or 0.0)
                        break
            except Exception as _e:
                EXCEPTION_LOG.record("main.record_sync_trade_score", _e)

        expected_close_side = ""
        if position_side == "BUY":
            expected_close_side = "SELL"
        elif position_side == "SELL":
            expected_close_side = "BUY"

        def _trade_score(trade_item: dict[str, Any]) -> tuple[float, float]:
            trade_side = str(trade_item.get("side", "") or "").upper()
            trade_qty = abs(float(trade_item.get("qty", 0) or 0.0))
            trade_price = float(trade_item.get("price", 0) or 0.0)
            side_match = 1 if expected_close_side and trade_side == expected_close_side else 0
            qty_penalty = abs(trade_qty - quantity) if quantity > 0 else 0.0
            price_penalty = abs(trade_price - exit_price) if exit_price > 0 and trade_price > 0 else 0.0
            return (side_match, -qty_penalty - price_penalty)

        def _order_score(order_item: dict[str, Any]) -> tuple[int, float]:
            order_side = str(order_item.get("side", "") or "").upper()
            executed_qty = abs(float(order_item.get("executedQty", 0) or 0.0))
            side_match = 1 if expected_close_side and order_side == expected_close_side else 0
            qty_penalty = abs(executed_qty - quantity) if quantity > 0 else 0.0
            return (side_match, -qty_penalty)

        try:
            order_id_to_coid: dict[int, str] = {}
            recent_orders = await self.client.get_all_orders(self.symbol, limit=80)
            for o in recent_orders:
                oid = int(o.get("orderId", 0) or 0)
                coid = str(o.get("clientOrderId", o.get("clientAlgoId", "")) or "").strip()
                if oid > 0 and coid:
                    order_id_to_coid[oid] = coid

            from collections import defaultdict
            close_order_ids: set[int] = set()
            for o in recent_orders:
                try:
                    oid0 = int(o.get("orderId", 0) or 0)
                except (TypeError, ValueError):
                    oid0 = 0
                if oid0 > 0 and str(o.get("status", "") or "").upper() == "FILLED" and is_close_like_order(o):
                    close_order_ids.add(oid0)
            recent_trades = await self.client.get_user_trades(self.symbol, limit=80)
            order_fills: dict[int, list[dict[str, Any]]] = defaultdict(list)
            for tr in recent_trades:
                oid = int(tr.get("orderId", 0) or 0)
                if oid <= 0:
                    continue
                realized_pnl = float(tr.get("realizedPnl", 0) or 0.0)
                trade_side = str(tr.get("side", "") or "").upper()
                if abs(realized_pnl) <= 1e-12 and oid not in close_order_ids and trade_side != expected_close_side:
                    continue
                order_fills[oid].append(tr)

            best_oid = 0
            best_score: tuple[float, float, int] | None = None
            if order_fills:
                for oid, fills in order_fills.items():
                    latest_fill = max(fills, key=lambda f: int(f.get("time", 0) or 0))
                    dt_ms = int(latest_fill.get("time", 0) or 0)
                    close_side = str(latest_fill.get("side", "") or "").upper()
                    realized_sum = sum(float(f.get("realizedPnl", 0) or 0.0) for f in fills)
                    qty_sum = sum(abs(float(f.get("qty", 0) or 0.0)) for f in fills)
                    px_sum = sum(float(f.get("price", 0) or 0.0) * abs(float(f.get("qty", 0) or 0.0)) for f in fills)
                    vwap = (px_sum / qty_sum) if qty_sum > 0 else float(latest_fill.get("price", 0) or 0.0)
                    pseudo_trade = {
                        "side": close_side,
                        "realizedPnl": realized_sum,
                        "qty": qty_sum,
                        "price": vwap,
                    }
                    score3 = _trade_score(pseudo_trade)
                    score = (score3[0], score3[1], int(dt_ms))
                    if best_score is None or score > best_score:
                        best_score = score
                        best_oid = oid

            if best_oid > 0 and best_score is not None:
                fills = order_fills.get(best_oid) or []
                latest_fill = max(fills, key=lambda f: int(f.get("time", 0) or 0))
                trade_time_ms = int(latest_fill.get("time", 0) or 0)
                close_side = str(latest_fill.get("side", "") or "").upper()
                total_pnl = sum(float(f.get("realizedPnl", 0) or 0.0) for f in fills)
                total_qty = sum(abs(float(f.get("qty", 0) or 0.0)) for f in fills)
                px_sum = sum(float(f.get("price", 0) or 0.0) * abs(float(f.get("qty", 0) or 0.0)) for f in fills)
                vwap = (px_sum / total_qty) if total_qty > 0 else float(latest_fill.get("price", 0) or 0.0)
                if close_side in {"BUY", "SELL"}:
                    close_fill_side = close_side
                    # Infer position side from close fill only when local side missing
                    if position_side not in {"BUY", "SELL"}:
                        position_side = self._normalize_position_side("", close_side=close_side)
                if vwap > 0:
                    exit_price = vwap
                if total_qty > 0:
                    quantity = total_qty
                pnl_usd = total_pnl
                try:
                    fee_usd = await _fee_usd_from_user_trades(self.client, fills, price_cache={})
                except Exception:
                    fee_usd = 0.0
                if trade_time_ms > 0:
                    closed_at = trade_time_ms / 1000.0
                    signal_suffix = trade_time_ms
                order_id = int(best_oid or 0)
                client_order_id = str(order_id_to_coid.get(order_id, "") or "").strip()
                if order_id > 0:
                    signal_suffix = order_id if trade_time_ms <= 0 else int(f"{order_id}{trade_time_ms}")
                signal_type = "V5_SYNC_TRADE_MATCH"

            filled_orders = [o for o in recent_orders if str(o.get("status", "")).upper() == "FILLED"]
            if filled_orders and signal_type == "V5_SYNC_PRICE_FALLBACK":
                best_order = max(filled_orders, key=lambda o: (_order_score(o), int(o.get("updateTime", 0) or 0)))
                avg_price = float(best_order.get("avgPrice", 0) or 0.0)
                executed_qty = abs(float(best_order.get("executedQty", 0) or 0.0))
                update_time_ms = int(best_order.get("updateTime", 0) or 0)
                order_side = str(best_order.get("side", "") or "").upper()
                if avg_price > 0 and entry_price <= 0:
                    entry_price = avg_price
                if executed_qty > 0 and quantity <= 0:
                    quantity = executed_qty
                if order_side in {"BUY", "SELL"}:
                    close_fill_side = order_side
                    if position_side not in {"BUY", "SELL"}:
                        position_side = self._normalize_position_side("", close_side=order_side)
                if update_time_ms > 0:
                    closed_at = update_time_ms / 1000.0
                    order_id = int(best_order.get("orderId", 0) or 0)
                    signal_suffix = order_id if order_id > 0 else update_time_ms
                signal_type = "V5_SYNC_ORDER_MATCH"
                if order_id > 0:
                    client_order_id = str(order_id_to_coid.get(order_id, "") or "").strip()
        except Exception as e:
            self._logger.warning("[%s] Failed to enrich sync trade from exchange history: %s", self.symbol, e)

        if position_side not in {"BUY", "SELL"}:
            position_side = self._normalize_position_side(local_position.get("side", ""), close_side=close_fill_side)
        side = position_side

        if entry_price <= 0:
            entry_price = float(local_position.get("entry_price", 0.0) or self.state.entry_price or 0.0)
        if quantity <= 0:
            quantity = first_positive_qty(
                local_position.get("entry_qty"),
                local_position.get("position_qty"),
                getattr(self, "_last_open_fill_qty", 0.0),
                getattr(self, "_last_order_qty", 0.0),
            )
        if opened_at <= 0:
            opened_at = max(closed_at - 60.0, 0.0)

        raw_pnl = float(pnl_usd or 0.0)
        if is_implausible_hist_sync_fill(
            client_order_id=str(client_order_id or ""),
            entry_price=float(entry_price or 0.0),
            exit_price=float(exit_price or 0.0),
            realized_pnl=raw_pnl,
        ):
            self._logger.warning(
                "[%s] Skip implausible sync fill: coid=%s entry=%.4f exit=%.4f pnl=%.4f",
                self.symbol, client_order_id, float(entry_price or 0.0), float(exit_price or 0.0), raw_pnl,
            )
            return
        if abs(raw_pnl) <= 1e-12 and entry_price > 0 and exit_price > 0 and quantity > 0:
            pnl_usd = compute_pnl_usd(side, entry_price, exit_price, quantity)

        # Calculate pnl_r for sync trades
        stop_loss = float(local_position.get("stop_loss", 0.0) or 0.0)
        risk_usd = abs(entry_price - stop_loss) * quantity if entry_price > 0 and stop_loss > 0 and quantity > 0 else 0.0

        # Derive outcome from actual PnL, not the other way around
        if pnl_usd > 0:
            outcome = "tp"
        elif pnl_usd < 0:
            outcome = "sl"

        missing: list[str] = []
        if not str(open_client_order_id or "").strip():
            missing.append("open_client_order_id")
        if not str(client_order_id or "").strip():
            missing.append("close_client_order_id")
        if float(opened_at or 0.0) <= 0 or float(entry_price or 0.0) <= 0 or float(quantity or 0.0) <= 0:
            missing.append("open_fill")
        if float(closed_at or 0.0) <= 0 or float(exit_price or 0.0) <= 0 or float(quantity or 0.0) <= 0:
            missing.append("close_fill")
        if missing:
            try:
                self._record_execution_event(
                    stage="sync",
                    event="SYNC_TRADE_INCOMPLETE",
                    reason=_compose_parity_invalid_reason(f"sync_trade:{signal_type}", missing),
                    side=str(side or ""),
                    client_order_id=str(client_order_id or "").strip(),
                    order_id=int(order_id or 0),
                    position_lifecycle_id=str(open_client_order_id or "").strip() or str(client_order_id or "").strip(),
                    fill_price=float(exit_price or 0.0),
                    fill_qty=float(quantity or 0.0),
                    payload={
                        "signal_type": str(signal_type or ""),
                        "missing": list(missing),
                        "entry_price": float(entry_price or 0.0),
                        "exit_price": float(exit_price or 0.0),
                        "quantity": float(quantity or 0.0),
                    },
                )
            except Exception as _e:
                EXCEPTION_LOG.record("main.record_sync_trade_incomplete", _e)
        trade = TradeRecord(
            signal_id=str(client_order_id or "").strip() or f"sync_{self.symbol}_{signal_suffix}",
            position_lifecycle_id=str(open_client_order_id or "").strip() or str(client_order_id or "").strip(),
            order_id=int(order_id or 0),
            client_order_id=str(client_order_id or "").strip(),
            open_client_order_id=str(open_client_order_id or ""),
            close_client_order_id=str(client_order_id or "").strip(),
            open_fill_ts=opened_at,
            open_fill_price=entry_price,
            open_fill_qty=quantity,
            close_fill_ts=closed_at,
            close_fill_price=exit_price,
            close_fill_qty=quantity,
            symbol=self.symbol,
            side=side,
            entry_price=entry_price,
            exit_price=exit_price,
            quantity=quantity,
            pnl_usd=pnl_usd,
            fee_usd=float(fee_usd or 0.0),
            pnl_r=pnl_usd / risk_usd if risk_usd > 0 else 0.0,
            outcome=outcome,
            opened_at=opened_at,
            closed_at=closed_at,
            omega_at_entry=float(self.state.entry_omega or 0.0),
            signal_type=signal_type,
            # TRADE_MATCH = real exchange fill (show in 历史持仓); PRICE_FALLBACK = ghost bookkeeping
            exit_reason_cn=(
                "交易所平仓"
                if str(signal_type or "").upper() in {"V5_SYNC_TRADE_MATCH", "V5_SYNC_ORDER_MATCH"}
                else "断线同步"
            ),
            # Sync/desync bookkeeping must not pollute strategy parity / win-rate samples
            invalid_for_parity=True,
            invalid_reason=f"sync_trade:{signal_type}",
        )
        self.state_writer.record_trade(trade)
        self.state_writer.flush()
        try:
            state_dir = Path(getattr(self.state_writer, "_dir", DASHBOARD_STATE_DIR))
            if _maybe_trigger_sync_cooldown(state_dir=state_dir, symbol=self.symbol, signal_type=signal_type):
                es2 = read_event_state(state_dir=state_dir)
                self._record_execution_event(
                    stage="sync",
                    event="SYNC_COOLDOWN_TRIGGERED",
                    reason=str(es2.reason or ""),
                    side=str(side or ""),
                    client_order_id=str(client_order_id or "").strip(),
                    order_id=int(order_id or 0),
                    position_lifecycle_id=str(open_client_order_id or "").strip() or str(client_order_id or "").strip(),
                    payload={"auto_cooldown_until": float(getattr(es2, "auto_cooldown_until", 0.0) or 0.0)},
                )
                self.state_writer.flush()
        except Exception as _e:
            EXCEPTION_LOG.record("main.record_sync_trade_outer_flush", _e)

    async def _infer_sync_outcome(
        self,
        local_position: dict[str, Any],
        last_price: float,
    ) -> tuple[str, float]:
        """Infer offline close outcome using recent Binance order/trade history first, then price fallback."""
        try:
            recent_orders = await self.client.get_all_orders(self.symbol, limit=20)
            filled_algo_orders = [
                o for o in recent_orders
                if str(o.get("status", "")).upper() == "FILLED"
                and str(o.get("type", "")).upper() in {"STOP_MARKET", "TAKE_PROFIT_MARKET"}
            ]
            if filled_algo_orders:
                latest = max(filled_algo_orders, key=lambda o: int(o.get("updateTime", 0) or 0))
                order_type = str(latest.get("type", "")).upper()
                avg_price = float(latest.get("avgPrice", 0) or 0)
                stop_price = float(latest.get("stopPrice", 0) or 0)
                exit_price = avg_price if avg_price > 0 else stop_price if stop_price > 0 else last_price
                outcome = "tp" if order_type == "TAKE_PROFIT_MARKET" else "sl"
                return outcome, exit_price

            recent_trades = await self.client.get_user_trades(self.symbol, limit=20)
            if recent_trades:
                latest_trade = max(recent_trades, key=lambda t: int(t.get("time", 0) or 0))
                realized_pnl = float(latest_trade.get("realizedPnl", 0) or 0)
                exit_price = float(latest_trade.get("price", 0) or 0) or last_price
                if realized_pnl > 0:
                    return "tp", exit_price
                if realized_pnl < 0:
                    return "sl", exit_price
        except Exception as e:
            self._logger.warning("[%s] Failed to infer sync outcome from history: %s", self.symbol, e)

        stop_loss = float(local_position.get("stop_loss", 0.0) or 0.0)
        local_side = str(local_position.get("side", "NONE") or "NONE").upper()
        if local_side == "LONG" and stop_loss > 0 and last_price > 0:
            return ("sl", last_price) if last_price <= stop_loss else ("tp", last_price)
        if local_side == "SHORT" and stop_loss > 0 and last_price > 0:
            return ("sl", last_price) if last_price >= stop_loss else ("tp", last_price)
        return "sl", last_price

    async def sync_position_from_exchange(self) -> None:
        """Reconcile local trader state with exchange after reconnect."""
        if self.dry_run:
            return

        try:
            local_status = self.get_status()
            trader_state = local_status.get("v5_state", {})
            local_position = trader_state.get("position") or {}
            pos_obj = getattr(self.trader, "_position", None)
            local_has_position = pos_obj is not None
            local_confirmed_open = bool(local_has_position and bool(getattr(pos_obj, "confirmed", True)))
            local_pending_open = bool(local_has_position and (not bool(getattr(pos_obj, "confirmed", True))))
            cooldown_seconds = float(getattr(self.trader, "cooldown", 0) or 0) * 180.0

            try:
                exchange_pos = await self.client.get_position(self.symbol)
            except Exception as e:
                from engine.live import incident_sm
                incident_sm.note_position_unknown(f"{type(e).__name__}:{e}")
                self._logger.warning("[%s] Reconnect sync: position fetch failed, not declaring closed: %s", self.symbol, e)
                return
            try:
                open_orders = await self.client.get_open_orders(self.symbol)
                open_algo_orders = await self.client.get_open_algo_orders(self.symbol)
            except Exception as e:
                from engine.live import incident_sm
                incident_sm.note_order_unknown(self.symbol, f"{type(e).__name__}:{e}")
                self._logger.warning("[%s] Reconnect sync: order book UNKNOWN, not declaring closed: %s", self.symbol, e)
                return
            from engine.live.protection_truth import UNKNOWN, snapshot_from_payloads
            from engine.live import incident_sm as _ism
            snap = snapshot_from_payloads(
                open_orders,
                open_algo_orders,
                symbol=self.symbol,
                protective_filter=self._is_stop_like_order,
            )
            if snap.state == UNKNOWN:
                _ism.note_order_unknown(self.symbol, snap.error)
                self._logger.warning("[%s] Reconnect sync: protection UNKNOWN (%s) — hold local", self.symbol, snap.error)
                return
            _ism.note_order_ok(self.symbol)
            protective_orders = [
                o for o in snap.orders
                if self._is_stop_like_order(o) or str(o.get("type", o.get("orderType", o.get("algoType", ""))) or "").upper() == "TAKE_PROFIT_MARKET"
            ]

            if local_pending_open and not exchange_pos:
                # Unconfirmed local open with flat exchange = aborted/failed open ghost.
                # Clear it; do NOT invent a sync close trade.
                age_s = 0.0
                try:
                    age_s = max(0.0, time.time() - float(getattr(pos_obj, "entry_time", 0.0) or 0.0))
                except Exception:
                    age_s = 0.0
                self._logger.warning(
                    "[%s] Reconnect sync: unconfirmed local open with flat exchange (age=%.1fs); aborting ghost.",
                    self.symbol,
                    age_s,
                )
                try:
                    self.trader.abort_open()
                except Exception as _e:
                    EXCEPTION_LOG.record("main.sync_abort_unconfirmed_ghost", _e)
                self.state.position_open = False
                self.state.entry_price = 0.0
                self.state.unrealized_pnl = 0.0
                return

            if local_confirmed_open and not exchange_pos:
                side_label, qty, entry_price, entry_ts, risk = self._local_open_snapshot()
                self._logger.warning(
                    "[%s] Reconnect sync: local position exists but exchange is flat — reconstructing from fills",
                    self.symbol,
                )
                outcome = await self._reconstruct_exchange_close(
                    side_label=side_label,
                    entry_ts=entry_ts,
                    qty=qty,
                    entry_price=entry_price,
                    risk_distance=risk,
                )
                if outcome == "held":
                    return
                try:
                    await self._cancel_orders(context="SYNC_FLAT", scope="all")
                except Exception as _e:
                    EXCEPTION_LOG.record("main.sync_flat_cancel", _e)
                return

            if local_has_position and exchange_pos:
                await self._sync_open_with_exchange(exchange_pos, protective_orders, local_position)
                return

            if (not local_has_position) and exchange_pos:
                amt = float(exchange_pos.get("positionAmt", 0) or 0)
                # Live restart / reconnect: exchange positions are usually this system's
                # own trades — always adopt so exits stay managed. (Parity must not leave them naked.)
                self._logger.warning(
                    "[%s] Reconnect sync: exchange has position %.8f while local is flat; adopting for managed exits.",
                    self.symbol,
                    amt,
                )
                await self._adopt_exchange_orphan_position(exchange_pos, protective_orders)
                return

            self.state.position_open = False
            self.state.entry_price = 0.0
            self.state.unrealized_pnl = 0.0
        except Exception as e:
            self._logger.error("[%s] sync_position_from_exchange failed: %s", self.symbol, e)

    def _local_open_snapshot(self) -> tuple[str, float, float, float, float]:
        """side, qty, entry, entry_ts, risk_distance from trader/state."""
        pos_obj = getattr(self.trader, "_position", None)
        side_label = ""
        qty = 0.0
        entry_price = 0.0
        entry_ts = 0.0
        risk = 0.0
        try:
            if pos_obj is not None:
                qty = abs(float(getattr(pos_obj, "position_qty", 0.0) or getattr(pos_obj, "quantity", 0.0) or 0.0))
                side_label = self._normalize_position_side(getattr(pos_obj, "side", ""))
                entry_price = float(getattr(pos_obj, "entry_price", 0.0) or 0.0)
                entry_ts = float(getattr(pos_obj, "entry_time", 0.0) or 0.0)
                risk = abs(float(getattr(pos_obj, "risk_distance", 0.0) or 0.0))
        except Exception:
            pass
        if entry_price <= 0:
            entry_price = float(getattr(self.state, "entry_price", 0.0) or 0.0)
        if qty <= 0:
            try:
                qty = abs(float(getattr(self, "_last_open_fill_qty", 0.0) or 0.0))
            except Exception:
                qty = 0.0
        if entry_ts <= 0:
            try:
                entry_ts = float(getattr(self, "_last_open_fill_ts", 0.0) or 0.0)
            except Exception:
                entry_ts = 0.0
        return str(side_label or ""), float(qty), float(entry_price), float(entry_ts), float(risk)

    def _event_mode_blocks_open(self) -> tuple[bool, str]:
        from engine.live.exec_safety import event_mode_blocks_opens

        sw = getattr(self, "state_writer", None)
        sd = getattr(sw, "_dir", None) if sw is not None else None
        return event_mode_blocks_opens(
            state_writer=sw,
            state_dir=sd,
            event_mode=str(getattr(self, "event_mode", "") or ""),
        )

    async def _sync_open_with_exchange(
        self,
        exchange_pos: dict[str, Any],
        protective_orders: list[dict[str, Any]] | None,
        local_position: dict[str, Any] | None,
    ) -> None:
        """Local + exchange both open: confirm pending fill and restore the original SL.

        Never rebuild the stop from ATR (orphan path). Never wipe local state.
        """
        amt = float(exchange_pos.get("positionAmt", 0) or 0)
        exchange_qty = abs(amt)
        exchange_leverage = int(float(exchange_pos.get("leverage", self.leverage) or self.leverage) or self.leverage)
        self.leverage = exchange_leverage
        try:
            self.trader.set_actual_leverage(exchange_leverage)
        except Exception:
            pass
        pos_obj = getattr(self.trader, "_position", None)
        logical = self._normalize_position_side(getattr(pos_obj, "side", "") if pos_obj is not None else "")
        if logical not in {"LONG", "SHORT"}:
            logical = "LONG" if amt > 0 else "SHORT"
        try:
            if pos_obj is not None and (not bool(getattr(pos_obj, "confirmed", True))):
                fill_ts = float(time.time())
                if float(exchange_pos.get("updateTime", 0) or 0) > 0:
                    fill_ts = float(exchange_pos.get("updateTime", 0) or 0) / 1000.0
                self.trader.confirm_open_filled(entry_time=fill_ts, quantity=float(exchange_qty or 0.0))
                self._last_open_fill_ts = time.time()
                self._logger.warning(
                    "[%s] Reconnect sync: confirmed pending local open from exchange qty=%.8f",
                    self.symbol,
                    float(exchange_qty or 0.0),
                )
        except Exception as e:
            self._logger.warning("[%s] Reconnect sync: confirm_open_filled failed: %s", self.symbol, e)
        local_qty = 0.0
        try:
            local_qty = abs(float(getattr(pos_obj, "position_qty", 0.0) or 0.0)) if pos_obj is not None else 0.0
            if local_qty <= 0:
                local_qty = float((local_position or {}).get("entry_qty", 0.0) or 0.0)
        except (TypeError, ValueError):
            local_qty = 0.0
        if local_qty > 0 and exchange_qty + 1e-8 < local_qty:
            self._logger.warning(
                "[%s] Reconnect sync: partial reduce detected local_qty=%.8f exchange_qty=%.8f",
                self.symbol,
                local_qty,
                exchange_qty,
            )
            try:
                if pos_obj is not None:
                    pos_obj.position_qty = float(exchange_qty)
            except Exception:
                pass
        stop_loss = 0.0
        try:
            if pos_obj is not None:
                stop_loss = float(getattr(pos_obj, "stop_loss", 0.0) or 0.0)
        except (TypeError, ValueError):
            stop_loss = 0.0
        if stop_loss <= 0:
            stop_loss = float((local_position or {}).get("stop_loss", 0.0) or 0.0)
        try:
            if stop_loss > 0 and exchange_leverage > 0:
                stop_loss, _, _, _ = self.trader.calibrate_stop_loss(
                    float(exchange_pos.get("entryPrice", self.state.entry_price) or self.state.entry_price),
                    Side.LONG if logical == "LONG" else Side.SHORT,
                    float(stop_loss),
                    leverage=float(exchange_leverage),
                )
        except Exception as _e:
            EXCEPTION_LOG.record("main.sync_position_protective_orders", _e)
        restore_cooldown_s = float(os.environ.get("PROTECTIVE_RESTORE_COOLDOWN_S", "180") or 180)
        last_restore_ts = float(getattr(self, "_last_protective_restore_ts", 0.0) or 0.0)
        sl_side = "SELL" if logical == "LONG" else "BUY"
        match_ps = self._exchange_position_side(logical)
        if not match_ps:
            self._logger.warning("[%s] POSITION_MODE_UNKNOWN: skip sync protective match", self.symbol)
            return
        has_stop = self._has_matching_stop_order(
            protective_orders or [],
            side=sl_side,
            position_side=match_ps,
            stop_price=stop_loss,
            quantity=exchange_qty,
        )
        if not has_stop and (time.time() - last_restore_ts) >= restore_cooldown_s:
            if stop_loss > 0 and exchange_qty > 0:
                try:
                    await self._cancel_orders(context="CLAMPED_PROTECTIVE_STOP", scope="protective_only")
                    protective_orders = []
                except Exception as _e:
                    EXCEPTION_LOG.record("main.sync_position_protective_reset", _e)
                await self._ensure_protective_stop(
                    position_side=logical,
                    exchange_qty=exchange_qty,
                    stop_loss=stop_loss,
                    protective_orders=protective_orders,
                    restore_cooldown_s=restore_cooldown_s,
                )
        elif not has_stop:
            self._logger.warning(
                "[%s] Reconnect sync: skip stop restore by cooldown remaining=%.1fs",
                self.symbol,
                max(0.0, restore_cooldown_s - (time.time() - last_restore_ts)),
            )
        self.state.position_open = exchange_qty > 0
        self.state.entry_price = float(exchange_pos.get("entryPrice", self.state.entry_price) or self.state.entry_price)
        self.state.unrealized_pnl = float(exchange_pos.get("unRealizedProfit", 0) or 0.0)

    async def _commit_exchange_close(self, evidence, *, side_label: str, entry_price: float, qty: float, risk_distance: float) -> None:
        from engine.live.phantom_close import CloseEvidence
        from engine.live.position_caps import clear_closing

        ev: CloseEvidence = evidence
        try:
            from engine.live.phantom_close import apply_strategy_close_label

            apply_strategy_close_label(
                ev,
                str(getattr(self, "_pending_strategy_close_event", "") or ""),
            )
        except Exception:
            pass
        try:
            self._pending_strategy_close_event = ""
        except Exception:
            pass
        try:
            self.trader.force_flatten()
            self.trader.confirm_flatten_complete()
        except Exception as _e:
            EXCEPTION_LOG.record("exchange_close.flatten", _e)
        try:
            self._last_close_fill_ts = float(ev.fill_ts or time.time())
        except Exception:
            self._last_close_fill_ts = time.time()
        self._clear_open_fill_mark()
        try:
            if self.state_writer and getattr(self.state_writer, "_state", None) is not None:
                getattr(self.state_writer._state, "exchange_positions", {}).pop(self.symbol, None)
        except Exception as _e:
            EXCEPTION_LOG.record("exchange_close.evict_cache", _e)
        self.state.position_open = False
        self.state.entry_price = 0.0
        self.state.unrealized_pnl = 0.0
        self.state.entry_omega = 0.0
        try:
            clear_closing(str(self.symbol or "").upper())
        except Exception:
            pass
        coin = str(self.symbol or "").replace("USDT", "")
        risk_usd = float(risk_distance) * float(qty or 0.0)
        if risk_usd <= 1e-12 and float(entry_price or 0.0) > 0 and float(qty or 0.0) > 0:
            risk_usd = abs(float(entry_price) * float(qty) * 0.01)
        pnl_r = float(ev.realized_pnl) / risk_usd if ev.pnl_known and risk_usd > 1e-12 else 0.0
        if ev.pnl_known:
            try:
                from engine.exit_audit import exit_auditor
                rec = exit_auditor.record_exit(
                    coin=coin,
                    side=str(side_label or ""),
                    pnl_r=float(pnl_r),
                    exit_reason=str(ev.exit_reason or "CLOSE_STOP"),
                    omega=float(getattr(self.trader, "_cur_omega", 0.0) or 0.0),
                    hold_bars=0,
                    source="live",
                    verified=True,
                    entry_price=float(entry_price or 0.0),
                    exit_price=float(ev.exit_price or 0.0),
                )
                if rec is not None:
                    from engine.learning_loop import learning_loop as _ll
                    _ll.on_trade_result(
                        coin=coin,
                        pnl_r=float(pnl_r),
                        exit_reason=str(ev.exit_reason or "CLOSE_STOP"),
                        omega=float(getattr(self.trader, "_cur_omega", 0.0) or 0.0),
                        omega_low=float(getattr(self.trader, "omega_low", 0.0) or 0.0),
                        edge_thr=float(getattr(self.trader, "edge_thr", 0.0) or 0.0),
                        source="live",
                    )
            except Exception as _e:
                EXCEPTION_LOG.record("exchange_close.audit", _e)
        if self.state_writer:
            try:
                oid = int(ev.order_id or 0)
                coid = str(ev.client_order_id or "")
                open_coid = str(getattr(self, "_last_open_client_order_id", "") or "")
                trade = TradeRecord(
                    signal_id=open_coid or coid or f"ex_{self.symbol}_{int(time.time() * 1000)}",
                    position_lifecycle_id=open_coid or coid,
                    order_id=oid,
                    client_order_id=coid,
                    open_client_order_id=open_coid,
                    close_client_order_id=coid,
                    open_fill_ts=float(getattr(self, "_last_open_fill_ts", 0.0) or 0.0),
                    open_fill_price=float(getattr(self, "_last_open_fill_price", 0.0) or 0.0) or float(entry_price or 0.0),
                    open_fill_qty=float(getattr(self, "_last_open_fill_qty", 0.0) or 0.0) or float(qty or 0.0),
                    close_fill_ts=float(ev.fill_ts or time.time()),
                    close_fill_price=float(ev.exit_price or 0.0),
                    close_fill_qty=float(ev.qty or qty or 0.0),
                    symbol=self.symbol,
                    side=str(side_label or ""),
                    entry_price=float(entry_price or 0.0),
                    exit_price=float(ev.exit_price or 0.0),
                    quantity=float(ev.qty or qty or 0.0),
                    pnl_usd=float(ev.realized_pnl or 0.0),
                    fee_usd=float(ev.fee_usd or 0.0),
                    pnl_r=float(pnl_r),
                    pnl_known=bool(ev.pnl_known),
                    outcome="tp" if float(ev.realized_pnl or 0.0) > 0 else "sl",
                    opened_at=float(getattr(self, "_last_open_ts", 0.0) or 0.0),
                    closed_at=float(ev.fill_ts or time.time()),
                    omega_at_entry=float(getattr(self.state, "entry_omega", 0.0) or 0.0),
                    signal_type="V5",
                    exit_reason_cn=str(ev.exit_reason_cn or ""),
                    invalid_for_parity=not bool(ev.pnl_known),
                    invalid_reason="" if ev.pnl_known else "unknown_pnl:phantom_flat",
                )
                self.state_writer.record_trade(trade)
                self.state_writer.flush()
            except Exception as _e:
                EXCEPTION_LOG.record("exchange_close.trade", _e)
        fill_reason = ev.filled_event_reason if ev.pnl_known else "phantom_flat"
        try:
            self._record_execution_event(
                stage="fill",
                event="ORDER_FILLED",
                reason=fill_reason,
                side=str(side_label or ""),
                client_order_id=str(ev.client_order_id or ""),
                order_id=int(ev.order_id or 0),
                fill_price=float(ev.exit_price or 0.0),
                fill_qty=float(ev.qty or qty or 0.0),
                payload={
                    "source": str(ev.source or ""),
                    "pnl_known": bool(ev.pnl_known),
                    "realized": float(ev.realized_pnl or 0.0),
                },
            )
        except Exception as _e:
            EXCEPTION_LOG.record("exchange_close.filled_event", _e)
        try:
            self._record_execution_event(
                stage="close",
                event="POSITION_CLOSED" if ev.pnl_known else "PHANTOM_POSITION_CLEARED",
                reason=str(ev.exit_reason or "PHANTOM_FLAT"),
                side=str(side_label or ""),
                payload={"pnl_known": bool(ev.pnl_known), "source": str(ev.source or "")},
            )
        except Exception as _e:
            EXCEPTION_LOG.record("exchange_close.closed_event", _e)

    async def _reconstruct_exchange_close(
        self,
        *,
        side_label: str,
        entry_ts: float,
        qty: float,
        entry_price: float,
        risk_distance: float = 0.0,
    ) -> str:
        """held | reconstructed | unknown. held = do not locally declare closed."""
        from engine.live import incident_sm
        from engine.live import phantom_close as pc

        ok, why = incident_sm.may_declare_local_flat(self.symbol)
        if not ok:
            try:
                self._record_execution_event(
                    stage="reconcile",
                    event="RECONCILE_HELD_INCIDENT",
                    reason=str(why),
                    side=str(side_label or ""),
                )
            except Exception:
                pass
            self._logger.warning("[%s] Reconcile held: %s — not declaring closed", self.symbol, why)
            return "held"
        fills: list | None = None
        fills_ok = False
        try:
            start_ms = int(max(0.0, (float(entry_ts) - 5.0) * 1000.0)) if float(entry_ts or 0.0) > 0 else None
            fills = await self.client.get_user_trades(
                self.symbol,
                limit=200,
                start_time_ms=start_ms,
            )
            fills_ok = isinstance(fills, list)
            if not fills_ok:
                incident_sm.note_order_unknown(self.symbol, "userTrades:MALFORMED")
        except Exception as e:
            incident_sm.note_order_unknown(self.symbol, f"userTrades:{type(e).__name__}:{e}")
            fills_ok = False
        income: list = []
        try:
            state_dir = Path(getattr(self.state_writer, "_dir", DASHBOARD_STATE_DIR))
            income = pc.load_income_rows(state_dir, self.symbol)
        except Exception:
            income = []
        ev, held = pc.reconstruct(
            fills=fills,
            fills_fetch_ok=fills_ok,
            income_rows=income,
            symbol=str(self.symbol or ""),
            local_side=str(side_label or ""),
            entry_ts=float(entry_ts or 0.0),
            local_qty=float(qty or 0.0),
            now_ts=time.time(),
        )
        if held:
            self._logger.warning(
                "[%s] Reconcile held: fill fetch failed — PnL unknown, book flatten still proceeds",
                self.symbol,
            )
            try:
                self._record_execution_event(
                    stage="reconcile",
                    event="RECONCILE_HELD_INCIDENT",
                    reason="userTrades_fetch_failed",
                    side=str(side_label or ""),
                )
            except Exception:
                pass
            return "held"
        if ev is None or not bool(getattr(ev, "pnl_known", False)):
            self._logger.warning(
                "[%s] Reconcile: no close-fill evidence — book flatten still proceeds",
                self.symbol,
            )
            return "no_evidence"
        await self._commit_exchange_close(
            ev,
            side_label=side_label,
            entry_price=entry_price,
            qty=qty,
            risk_distance=risk_distance,
        )
        return "reconstructed"

    def _clear_local_ghost_belief(
        self,
        *,
        side_label: str,
        qty: float,
        entry_price: float,
        reason: str,
    ) -> None:
        """Clear local open belief after an authoritative empty book. No TradeRecord."""
        try:
            self.trader.force_flatten()
            self.trader.confirm_flatten_complete()
        except Exception as _e:
            EXCEPTION_LOG.record("reconcile_book.flatten", _e)
        self._clear_open_fill_mark()
        try:
            if self.state_writer and getattr(self.state_writer, "_state", None) is not None:
                getattr(self.state_writer._state, "exchange_positions", {}).pop(self.symbol, None)
        except Exception as _e:
            EXCEPTION_LOG.record("reconcile_book.evict_cache", _e)
        self.state.position_open = False
        self.state.entry_price = 0.0
        self.state.unrealized_pnl = 0.0
        try:
            self.state.entry_omega = 0.0
        except Exception:
            pass
        try:
            from engine.live.position_caps import clear_closing
            clear_closing(str(self.symbol or "").upper())
        except Exception:
            pass
        try:
            self._record_execution_event(
                stage="reconcile",
                event="POSITION_RECONCILE_CLEARED",
                reason=str(reason or "EXCHANGE_AUTHORITATIVE_FLAT"),
                side=str(side_label or ""),
                payload={"qty": float(qty or 0.0), "entry": float(entry_price or 0.0)},
            )
        except Exception as _e:
            EXCEPTION_LOG.record("reconcile_book.event", _e)
        if self.state_writer:
            try:
                self.state_writer.flush()
            except Exception as _e:
                EXCEPTION_LOG.record("reconcile_book.flush", _e)

    async def reconcile_against_authoritative_book(
        self,
        open_map: dict[str, str],
        *,
        grace_open_s: float = 180.0,
    ) -> bool:
        """用交易所权威持仓账本校正本地信念。

        仅当本次 bulk 持仓查询成功（调用方保证）且本地认为持仓、
        而权威账本中无该币时，清除本地幽灵仓位：
        - 能还原成交则写真实平仓；不能还原也不编造 TradeRecord；
        - 无成交证据时发 POSITION_RECONCILE_CLEARED 事件留痕并清本地；
        - 刚开仓 grace 窗口内跳过（交易所回填可能滞后）。
        持仓查询失败不得走这条路径（调用方 positions_fetch_ok 保证）。
        """
        if self.dry_run:
            return False
        try:
            from engine.live import incident_sm
            if incident_sm.position_api_down():
                return False
            sym = str(self.symbol or "").upper().strip()
            if not sym or sym in {str(k or "").upper().strip() for k in open_map}:
                return False
            pos_obj = getattr(self.trader, "_position", None)
            trader_open = bool(getattr(self.trader, "has_position", False))
            state_open = bool(getattr(self.state, "position_open", False))
            if not (trader_open or state_open or pos_obj is not None):
                return False
            # 刚开仓 grace：交易所账本可能尚未回填
            entry_ts = 0.0
            try:
                entry_ts = float(getattr(pos_obj, "entry_time", 0.0) or 0.0)
            except Exception:
                entry_ts = 0.0
            try:
                fill_ts = float(getattr(self, "_last_open_fill_ts", 0.0) or 0.0)
            except Exception:
                fill_ts = 0.0
            if entry_ts > 0 and (time.time() - entry_ts) < float(grace_open_s):
                return False
            if fill_ts > 0 and (time.time() - fill_ts) < float(grace_open_s):
                return False
            from engine.live.position_caps import is_closing
            if is_closing(sym):
                return False
            side_label, qty, entry_price, snap_entry_ts, risk = self._local_open_snapshot()
            if snap_entry_ts > 0:
                entry_ts = snap_entry_ts
            outcome = await self._reconstruct_exchange_close(
                side_label=side_label,
                entry_ts=entry_ts,
                qty=qty,
                entry_price=entry_price,
                risk_distance=risk,
            )
            if outcome == "reconstructed":
                self._logger.warning(
                    "[%s] Reconcile: local believed open (side=%s qty=%.8f entry=%.8f) exchange flat → %s",
                    self.symbol, side_label or "?", qty, entry_price, outcome,
                )
                try:
                    await self._cancel_orders(context="PHANTOM_FLAT", scope="all")
                except Exception as _e:
                    EXCEPTION_LOG.record("reconcile_book.cancel_leftover", _e)
                return True
            # 权威账本已空。成交还原只负责损益，不得把手工平仓留成幽灵仓。
            self._clear_local_ghost_belief(
                side_label=side_label,
                qty=qty,
                entry_price=entry_price,
                reason=f"EXCHANGE_AUTHORITATIVE_FLAT:{outcome}",
            )
            self._logger.warning(
                "[%s] Reconcile: local believed open (side=%s qty=%.8f entry=%.8f) exchange flat → cleared (reconstruct=%s)",
                self.symbol, side_label or "?", qty, entry_price, outcome,
            )
            try:
                await self._cancel_orders(context="PHANTOM_FLAT", scope="all")
            except Exception as _e:
                EXCEPTION_LOG.record("reconcile_book.cancel_leftover", _e)
            return True
        except Exception as e:
            self._logger.error("[%s] reconcile_against_authoritative_book failed: %s", self.symbol, e)
            return False

    def _lookup_open_fill_ts(self) -> float:
        """Earliest market-open fill time for this symbol (memory, then jsonl)."""
        best = float(getattr(self, "_last_open_fill_ts", 0.0) or 0.0)
        rows: list[dict[str, Any]] = []
        try:
            st = getattr(self.state_writer, "_state", None) if self.state_writer else None
            rows = list(getattr(st, "execution_events", []) or []) if st is not None else []
        except Exception:
            rows = []
        if not rows:
            try:
                d = Path(getattr(self.state_writer, "_dir", "") or "") if self.state_writer else Path()
                p = d / "execution_events.jsonl"
                if p.is_file():
                    tail = p.read_text(encoding="utf-8").splitlines()[-8000:]
                    for line in tail:
                        if str(self.symbol) not in line or "ORDER_FILLED" not in line:
                            continue
                        try:
                            obj = json.loads(line)
                        except Exception:
                            continue
                        if isinstance(obj, dict):
                            rows.append(obj)
            except Exception:
                pass
        for e in reversed(rows):
            if not isinstance(e, dict):
                continue
            if str(e.get("symbol", "") or "") != str(self.symbol or ""):
                continue
            if str(e.get("event", "") or "") != "ORDER_FILLED":
                continue
            if "market_open" not in str(e.get("reason", "") or ""):
                continue
            bt = int(e.get("bar_ts_ms", 0) or 0)
            ts = float(e.get("ts", 0) or 0)
            cand = 0.0
            if bt > 1_000_000_000_000:
                cand = bt / 1000.0
            elif bt > 0:
                cand = float(bt)
            elif ts > 0:
                cand = ts
            if cand > 0:
                best = cand if best <= 0 else min(best, cand)
            break
        return float(best or 0.0)

    def _reconstruct_peak_price_frac(self, *, entry_price: float, side: Any, since_ts_ms: int) -> float:
        """Best favorable price move / entry since open, from warmup 3m bars."""
        ep = float(entry_price or 0.0)
        start_ms = int(since_ts_ms or 0)
        if ep <= 0 or start_ms <= 0:
            return 0.0
        is_long = True
        try:
            is_long = (side == Side.LONG) if side is not None and not isinstance(side, str) else str(side or "").upper() == "LONG"
        except Exception:
            is_long = str(side or "").upper() == "LONG"
        best = 0.0
        try:
            for k in list(getattr(self, "_init_klines_3m", None) or []):
                ts0 = int(k.get("timestamp", k.get("t", 0)) or 0)
                if ts0 < start_ms:
                    continue
                hi = float(k.get("high", k.get("h", 0.0)) or 0.0)
                lo = float(k.get("low", k.get("l", 0.0)) or 0.0)
                g = ((hi - ep) / ep) if is_long else ((ep - lo) / ep)
                if g > best:
                    best = float(g)
        except Exception:
            return best
        return best

    async def _adopt_exchange_orphan_position(
        self,
        exchange_pos: dict[str, Any],
        protective_orders: list[dict[str, Any]] | None = None,
    ) -> None:
        """Adopt an exchange-only position into local trader state.

        This prevents "orphan" live positions from losing strategy-managed exits.
        """
        try:
            if self.dry_run or not self.client:
                self._logger.error("[%s] orphan adopt refused: no live position query", self.symbol)
                return
            try:
                fresh = await self.client.get_position(self.symbol)
            except Exception as e:
                self._logger.error("[%s] orphan adopt refused: live position query failed: %s", self.symbol, e)
                return
            if not fresh or abs(float(fresh.get("positionAmt", 0) or 0.0)) <= 1e-12:
                self._logger.warning("[%s] orphan adopt skipped: live position is flat", self.symbol)
                return
            exchange_pos = fresh
            amt = float(exchange_pos.get("positionAmt", 0) or 0.0)
            qty = abs(amt)
            if qty <= 1e-12:
                return
            side = Side.LONG if amt > 0 else Side.SHORT
            entry_price = float(exchange_pos.get("entryPrice", 0) or 0.0)
            if entry_price <= 0:
                entry_price = float(self.state.last_price or 0.0)
            if entry_price <= 0:
                self._logger.warning("[%s] orphan adoption skipped: invalid entry price", self.symbol)
                return

            entry_time = float(exchange_pos.get("updateTime", 0) or 0.0) / 1000.0
            if entry_time <= 0:
                entry_time = time.time()

            try:
                ex_lev = int(float(exchange_pos.get("leverage", 0) or 0.0))
            except Exception:
                ex_lev = 0
            if ex_lev > 0:
                self.leverage = ex_lev
                try:
                    self.trader.set_actual_leverage(ex_lev)
                except Exception as _e:
                    EXCEPTION_LOG.record("main.adopt_orphan_set_leverage", _e)

            stop_loss = 0.0
            for o in (protective_orders or []):
                if not self._is_stop_like_order(o):
                    continue
                sp = float(o.get("stopPrice", o.get("triggerPrice", 0.0)) or 0.0)
                if sp <= 0:
                    continue
                if side == Side.LONG:
                    if sp < entry_price and (stop_loss <= 0 or sp > stop_loss):
                        stop_loss = sp
                else:
                    if sp > entry_price and (stop_loss <= 0 or sp < stop_loss):
                        stop_loss = sp

            atr = float(getattr(self.trader, "_cur_atr", float("nan")) or float("nan"))
            atr_distance = float(getattr(self.trader, "atr_sl", 1.0) or 1.0) * (atr if math.isfinite(atr) and atr > 0 else 0.0)
            if stop_loss > 0:
                risk_distance = max(abs(entry_price - stop_loss), 1e-8)
            else:
                risk_distance = max(atr_distance, entry_price * 0.002, 1e-8)
                stop_loss = (entry_price - risk_distance) if side == Side.LONG else (entry_price + risk_distance)

            try:
                if ex_lev > 0 and stop_loss > 0:
                    stop_loss, _, _, _ = self.trader.calibrate_stop_loss(
                        float(entry_price),
                        side,
                        float(stop_loss),
                        leverage=float(ex_lev),
                    )
                    risk_distance = max(abs(entry_price - stop_loss), 1e-8)
            except Exception as _e:
                EXCEPTION_LOG.record("main.adopt_orphan_risk_distance", _e)

            try:
                from engine.live.hold_trail_skip import isolate_lifecycle

                isolate_lifecycle(self.trader, reason="adopt")
            except Exception:
                pass
            self.trader._position = OpenPosition(
                side=side,
                entry_bar=int(getattr(self.trader, "_bar_idx", 0) or 0),
                entry_price=float(entry_price),
                entry_price_raw=float(entry_price),
                stop_loss=float(stop_loss),
                risk_distance=float(risk_distance),
                best_r=0.0,
                best_gain_pct=0.0,
                position_qty=float(qty),
                cost_per_side=float(getattr(self.trader, "cost_per_side", 0.0) or 0.0),
                entry_time=float(entry_time),
                confirmed=True,
            )
            setattr(self.trader._position, "_hermes_tp_adopt_block", True)
            try:
                from engine.live.hold_trail_skip import bind_adopted_lifecycle

                bind_adopted_lifecycle(
                    self.trader,
                    self,
                    side=str(getattr(side, "value", side) or ""),
                )
            except Exception:
                pass
            try:
                persisted_best = 0.0
                st = getattr(self.state_writer, "_state", None) if self.state_writer else None
                snap = (getattr(st, "agents", None) or {}).get(str(self.symbol or "")) if st is not None else None
                v5s = getattr(snap, "v5_state", None) if snap is not None else None
                p0 = (dict(v5s) if isinstance(v5s, dict) else {}).get("position") or {}
                if isinstance(p0, dict):
                    persisted_best = float(p0.get("best_gain_pct", 0.0) or 0.0)
                fill_ts = self._lookup_open_fill_ts()
                since = min((x for x in (float(entry_time or 0.0), float(fill_ts or 0.0)) if x > 0), default=float(entry_time or 0.0))
                since_ms = int(since * 1000.0)
                kline_frac = self._reconstruct_peak_price_frac(
                    entry_price=float(entry_price),
                    side=side,
                    since_ts_ms=since_ms,
                )
                mp = float(exchange_pos.get("markPrice", 0.0) or 0.0)
                self.trader.apply_adopted_best_gain(
                    kline_price_frac=kline_frac,
                    persisted_best_gain_pct=persisted_best,
                    mark_price=mp,
                )
            except Exception as _e:
                EXCEPTION_LOG.record("main.adopt_orphan_best_gain", _e)
            try:
                from engine.orthogonal.runtime import restore_adopted_lot
                loc = {}
                try:
                    st = self.get_status() if hasattr(self, "get_status") else {}
                    loc = ((st or {}).get("v5_state") or {}).get("position") or {}
                except Exception:
                    loc = {}
                restore_adopted_lot(self.trader, tags=loc if isinstance(loc, dict) else None)
            except Exception:
                pos = getattr(self.trader, "_position", None)
                if pos is not None and not getattr(pos, "origin_engine", ""):
                    pos.origin_engine = "LEGACY_UNKNOWN"
            pos = getattr(self.trader, "_position", None)
            if pos is not None:
                pos.origin_engine = "MANUAL_CUSTODY"
                pos.manual_custody = True
            self.trader._pending_signal_bar = -1
            self.trader._pending_signal_side = None
            self.trader._pending_omega = float("nan")
            self.trader._pending_tier = ""

            self.state.position_open = True
            self.state.entry_price = float(entry_price)
            self.state.unrealized_pnl = float(exchange_pos.get("unRealizedProfit", 0) or 0.0)
            self._last_open_fill_ts = float(entry_time)
            self._last_open_fill_price = float(entry_price)
            self._last_open_fill_qty = float(qty)
            self._last_close_fill_ts = 0.0

            # Quality flag: if the orphan was adopted with a sub-threshold omega
            # (no fresh signal backed it), mark it as a low-quality residual so the
            # rotation / cull logic can prioritize its exit instead of holding it.
            orphan_omega = float(getattr(self.trader, "_cur_omega", 0.0) or 0.0)
            om_low = float(getattr(self.trader, "omega_low", 0.0) or 0.0)
            self._orphan_low_quality = bool(om_low > 0.01 and orphan_omega < om_low)

            try:
                # A manual position may already have an operator stop. Refresh the
                # book and let _ensure_protective_stop replace it only after the
                # system stop is ACKed; never create an unprotected cancel-first gap.
                protective_orders = await self._get_protective_orders()
            except Exception as _e:
                EXCEPTION_LOG.record("main.adopt_orphan_protective_orders", _e)
            stop_restored = await self._ensure_protective_stop(
                position_side=("LONG" if side == Side.LONG else "SHORT"),
                exchange_qty=float(qty),
                stop_loss=float(stop_loss),
                protective_orders=protective_orders or [],
                restore_cooldown_s=0.0,
                force=True,
            )
            if not stop_restored:
                self._logger.error(
                    "[%s] Orphan adoption left position without protective stop. Keeping exchange position; heartbeat will retry stop.",
                    self.symbol,
                )

            coid = str(getattr(self, "_last_open_client_order_id", "") or "").strip()
            if not coid:
                coid = self._make_client_order_id("O")
                self._last_open_client_order_id = coid

            if self.state_writer and getattr(self.state_writer, "_state", None) is not None:
                try:
                    from dashboard.state import SignalRecord

                    exists = any(
                        str(getattr(s, "symbol", "") or "").upper() == str(self.symbol or "").upper()
                        and str(getattr(s, "client_order_id", "") or "").strip() == coid
                        for s in (self.state_writer._state.signals or [])
                    )
                    if not exists:
                        adopt_reason = "ORPHAN_EXCHANGE_POSITION_ADOPTED"
                        if getattr(self, "_orphan_low_quality", False):
                            adopt_reason = f"ORPHAN_LOW_OMEGA(om={orphan_omega:.2f}<{om_low:.2f})"
                        self.state_writer.record_signal(
                            SignalRecord(
                                timestamp=float(entry_time),
                                symbol=self.symbol,
                                signal_type="V5_SYNC_ADOPT",
                                side=("LONG" if side == Side.LONG else "SHORT"),
                                client_order_id=coid,
                                omega=float(getattr(self.trader, "_cur_omega", 0.0) or 0.0),
                                entry_price=float(entry_price),
                                action="executed",
                                reject_reason=adopt_reason,
                                signal_tier=getattr(self.trader, "signal_tier", ""),
                            )
                        )
                        self.state_writer.flush()
                except Exception as e:
                    self._logger.warning("[%s] orphan adoption signal record failed: %s", self.symbol, e)

            self._logger.warning(
                "[%s] orphan position adopted: side=%s qty=%.8f entry=%.8f sl=%.8f",
                self.symbol,
                "LONG" if side == Side.LONG else "SHORT",
                qty,
                entry_price,
                stop_loss,
            )
        except Exception as e:
            self._logger.error("[%s] orphan adoption failed: %s", self.symbol, e)

    async def _sync_dashboard_state_after_trade(self, reason: str) -> None:
        if self.dry_run or not self.client or not self.state_writer:
            return
        try:
            status = self.get_status()
            trader_state = status.get("v5_state", {}) or {}
            position = trader_state.get("position") or {}
            indicators = trader_state.get("indicators", {}) or {}
            exchange_pos = await self.client.get_position(self.symbol)

            exchange_position_open = False
            exchange_position_side = "NONE"
            exchange_position_qty = 0.0
            exchange_entry_price = 0.0
            exchange_upnl = 0.0
            exchange_leverage = int(self.leverage or DEFAULT_LEVERAGE)

            if exchange_pos:
                amt = float(exchange_pos.get("positionAmt", 0) or 0.0)
                exchange_position_open = abs(amt) > 1e-12
                if exchange_position_open:
                    from engine.live.position_freshness import discard_stale_open_row
                    kept, why = discard_stale_open_row(
                        exchange_pos,
                        close_ts=float(getattr(self, "_last_close_fill_ts", 0.0) or 0.0),
                        open_ts=float(getattr(self, "_last_open_fill_ts", 0.0) or 0.0),
                    )
                    if kept is None and why == "STALE_OPEN_BEFORE_CLOSE":
                        self._logger.warning(
                            "[%s] Post-trade sync: ignore stale open snapshot (%s)",
                            self.symbol,
                            why,
                        )
                        exchange_position_open = False
                        exchange_pos = None
                if exchange_position_open:
                    exchange_position_side = "BUY" if amt > 0 else "SELL"
                    exchange_position_qty = abs(amt)
                    exchange_entry_price = float(exchange_pos.get("entryPrice", 0) or 0.0)
                    exchange_upnl = float(exchange_pos.get("unRealizedProfit", 0) or 0.0)
                    exchange_leverage = int(float(exchange_pos.get("leverage", self.leverage or DEFAULT_LEVERAGE) or (self.leverage or DEFAULT_LEVERAGE)))

            self.state.position_open = exchange_position_open
            self.state.entry_price = exchange_entry_price if exchange_position_open else 0.0
            self.state.unrealized_pnl = exchange_upnl if exchange_position_open else 0.0
            if exchange_leverage > 0:
                self.leverage = exchange_leverage
                self.trader.set_actual_leverage(exchange_leverage)

            account_info = await self.client.get_account_info()
            wallet_balance = float(account_info.get("totalWalletBalance", 0) or 0.0)
            total_margin_balance = float(account_info.get("totalMarginBalance", 1) or 1.0)
            initial_balance = float(getattr(self.state_writer._state.balance, "initial_balance", 0.0) or 0.0)
            if initial_balance <= 0 and wallet_balance > 0:
                initial_balance = wallet_balance
            self.state_writer._state.balance = AccountBalance(
                total_balance=wallet_balance,
                available_balance=float(account_info.get("availableBalance", 0) or 0.0),
                margin_used=float(account_info.get("totalInitialMargin", 0) or 0.0),
                unrealized_pnl=float(account_info.get("totalUnrealizedProfit", 0) or 0.0),
                margin_ratio=float(account_info.get("totalMaintMargin", 0) or 0.0) / total_margin_balance,
                initial_balance=initial_balance,
                timestamp=time.time(),
            )
            if exchange_position_open:
                self.state_writer._state.exchange_positions[self.symbol] = dash_state.ExchangePosition(
                    symbol=self.symbol,
                    side=exchange_position_side,
                    quantity=exchange_position_qty,
                    entry_price=exchange_entry_price,
                    unrealized_pnl=exchange_upnl,
                    leverage=int(exchange_leverage or self.leverage or DEFAULT_LEVERAGE),
                    margin_type=str(exchange_pos.get("marginType", "") or "") if isinstance(exchange_pos, dict) else "",
                    isolated_margin=float(exchange_pos.get("isolatedMargin", 0) or 0.0) if isinstance(exchange_pos, dict) else 0.0,
                    mark_price=float(exchange_pos.get("markPrice", 0) or 0.0) if isinstance(exchange_pos, dict) else 0.0,
                    liquidation_price=float(exchange_pos.get("liquidationPrice", 0) or 0.0) if isinstance(exchange_pos, dict) else 0.0,
                    update_time=float(exchange_pos.get("updateTime", 0) or 0.0) if isinstance(exchange_pos, dict) else time.time(),
                )
            else:
                self.state_writer._state.exchange_positions.pop(self.symbol, None)

            omega_display = float(indicators.get("omega", 0.0) or 0.0)
            entry_price = exchange_entry_price if exchange_entry_price > 0 else float(position.get("entry_price", 0.0) or 0.0)
            qty = exchange_position_qty if exchange_position_qty > 0 else float(position.get("entry_qty", 0.0) or 0.0)
            position_sl = float(position.get("stop_loss", 0.0) or 0.0)
            margin_used = 0.0
            if exchange_position_open and entry_price > 0 and qty > 0 and self.leverage > 0:
                margin_used = abs(entry_price * qty) / float(self.leverage)

            trade_totals = 0
            trade_wins = 0
            for t in list(getattr(self.state_writer._state, "trades", []) or []):
                if str(getattr(t, "symbol", "") or "") != self.symbol:
                    continue
                trade_totals += 1
                if str(getattr(t, "outcome", "") or "").lower() == "tp":
                    trade_wins += 1

            snap = dash_state.AgentSnapshot(
                symbol=self.symbol,
                ready=bool(status.get("ready", False)),
                bar_count=int(status.get("bar_count", 0) or 0),
                price=float(status.get("last_price", 0.0) or 0.0),
                price_change_percent=float(status.get("price_change_percent", 0.0) or 0.0),
                price_change_pct=float(status.get("price_change_percent", 0.0) or 0.0),
                omega=omega_display,
                kappa=0.0,
                position_open=exchange_position_open,
                position_side=exchange_position_side,
                position_entry=entry_price,
                position_qty=qty,
                position_pnl=self.state.unrealized_pnl,
                position_sl=position_sl,
                leverage=int(self.leverage or DEFAULT_LEVERAGE),
                margin_used=margin_used,
                last_signal="V5",
                last_reject_reason=str(getattr(self, "_last_filter_reject_reason", "") or ""),
                v5_state=trader_state,
                cooldown_active=False,
                consecutive_sl=0,
                total_trades=trade_totals,
                winning_trades=trade_wins,
                timestamp=time.time(),
            )
            self.state_writer.update_agent(snap)
            self.state_writer.flush()
            self._logger.info(
                "[%s] Post-trade exchange sync complete: %s pos_open=%s entry=%.8f upnl=%.4f",
                self.symbol,
                reason,
                exchange_position_open,
                entry_price,
                self.state.unrealized_pnl,
            )
        except Exception as e:
            self._logger.warning("[%s] Post-trade exchange sync failed (%s): %s", self.symbol, reason, e)

    async def _get_protective_orders(self) -> list[dict[str, Any]]:
        from engine.live.protection_truth import UNKNOWN, fetch_protection_snapshot, ProtectionBookUnknown

        snap = await fetch_protection_snapshot(
            self.client,
            self.symbol,
            protective_filter=lambda o: (
                self._is_stop_like_order(o)
                or str(o.get("type", o.get("orderType", o.get("algoType", ""))) or "").upper() == "TAKE_PROFIT_MARKET"
            ),
        )
        if snap.state == UNKNOWN:
            raise ProtectionBookUnknown(snap.error or "UNKNOWN")
        return list(snap.orders)

    async def _cancel_orders(self, *, context: str, scope: str) -> None:
        if not self.client or self.dry_run:
            return
        scope0 = str(scope or "").strip().lower()
        if scope0 == "all":
            await self.client.cancel_all_orders(self.symbol)
            return
        open_orders = await self.client.get_open_orders(self.symbol)
        open_algo_orders = await self.client.get_open_algo_orders(self.symbol)
        protective_open = [
            o for o in open_orders
            if self._is_stop_like_order(o) or str(o.get("type", "")).upper() == "TAKE_PROFIT_MARKET"
        ]
        protective_algo = [
            o for o in open_algo_orders
            if self._is_stop_like_order(o) or str(o.get("type", o.get("orderType", o.get("algoType", ""))) or "").upper() == "TAKE_PROFIT_MARKET"
        ]
        for o in protective_open:
            order_id = int(o.get("orderId", 0) or 0)
            coid = str(o.get("clientOrderId", "") or "")
            try:
                await self.client.cancel_order(
                    symbol=self.symbol,
                    order_id=order_id if order_id > 0 else None,
                    client_order_id=coid or None,
                )
            except Exception as e:
                self._logger.warning("[%s] cancel protective open order failed (%s): %s", self.symbol, context, e)
        for o in protective_algo:
            algo_id = int(o.get("algoId", 0) or 0)
            client_algo_id = str(o.get("clientAlgoId", "") or "")
            try:
                await self.client.cancel_algo_order(
                    symbol=self.symbol,
                    algo_id=algo_id if algo_id > 0 else None,
                    client_algo_id=client_algo_id or None,
                )
            except Exception as e:
                self._logger.warning("[%s] cancel protective algo order failed (%s): %s", self.symbol, context, e)

    async def _cancel_one_protective(self, order: dict, *, context: str) -> None:
        """Cancel one already-identified protective order. Never cancel-all."""
        if not self.client or self.dry_run or not isinstance(order, dict):
            return
        order_id = int(order.get("orderId", 0) or 0)
        coid = str(order.get("clientOrderId", "") or "")
        algo_id = int(order.get("algoId", 0) or 0)
        client_algo_id = str(order.get("clientAlgoId", "") or "")
        try:
            if algo_id > 0 or client_algo_id:
                await self.client.cancel_algo_order(
                    symbol=self.symbol,
                    algo_id=algo_id if algo_id > 0 else None,
                    client_algo_id=client_algo_id or None,
                )
            elif order_id > 0 or coid:
                await self.client.cancel_order(
                    symbol=self.symbol,
                    order_id=order_id if order_id > 0 else None,
                    client_order_id=coid or None,
                )
        except Exception as e:
            self._logger.warning("[%s] cancel one protective failed (%s): %s", self.symbol, context, e)

    def _order_type_upper(self, order: dict) -> str:
        return str(order.get("type", order.get("orderType", "")) or "").upper()

    def _is_stop_like_order(self, order: dict[str, Any]) -> bool:
        order_type = str(order.get("type", order.get("orderType", order.get("algoType", ""))) or "").upper()
        strategy_type = str(order.get("strategyType", order.get("stopType", order.get("workingType", ""))) or "").upper()
        orig_type = str(order.get("origType", order.get("planType", "")) or "").upper()
        trigger_price = float(order.get("stopPrice", order.get("triggerPrice", 0.0)) or 0.0)
        tp_like = {
            "STOP_MARKET", "STOP", "STOP_LOSS", "STOP_LOSS_MARKET",
            "TAKE_PROFIT", "TAKE_PROFIT_MARKET", "TRAILING_STOP_MARKET",
        }
        if order_type in tp_like:
            return True
        if orig_type in tp_like:
            return True
        if order_type == "CONDITIONAL" and trigger_price > 0:
            return True
        if strategy_type in tp_like or strategy_type in {"TAKE_PROFIT", "TAKE_PROFIT_MARKET"}:
            return True
        return False

    def _has_matching_stop_order(
        self,
        orders: list[dict[str, Any]],
        *,
        side: str,
        position_side: str,
        stop_price: float,
        stop_price_tol: float = 0.0,
        quantity: float,
    ) -> bool:
        side_upper = str(side or "").upper()
        position_side_upper = str(position_side or "").upper()
        for order in orders:
            if not self._is_stop_like_order(order):
                continue
            order_side = str(order.get("side", "") or "").upper()
            order_position_side = str(order.get("positionSide", "") or "").upper()
            if order_side and order_side != side_upper:
                continue
            if order_position_side and order_position_side != position_side_upper:
                continue
            order_stop = float(order.get("stopPrice", order.get("triggerPrice", 0.0)) or 0.0)
            if stop_price > 0 and order_stop > 0:
                tol = float(stop_price_tol or 0.0)
                if tol <= 0:
                    tol = max(1e-8, abs(float(stop_price)) * 0.003)
                if abs(order_stop - float(stop_price)) <= tol:
                    pass
                elif side_upper == "SELL" and order_stop > float(stop_price):
                    pass
                elif side_upper == "BUY" and order_stop < float(stop_price):
                    pass
                else:
                    continue
            order_qty = float(order.get("origQty", order.get("quantity", order.get("qty", 0.0))) or 0.0)
            if quantity > 0 and order_qty > 0:
                if abs(order_qty - float(quantity)) > max(1e-8, abs(float(quantity)) * 0.05):
                    continue
            return True
        return False

    def _exchange_position_side(self, logical: str) -> str | None:
        """LONG/SHORT/BOTH only when account mode is known. None = do not guess."""
        client = getattr(self, "client", None)
        if client is None:
            return None
        fn = getattr(client, "try_resolve_position_side", None)
        if callable(fn):
            return fn(logical)
        if getattr(client, "hedge_mode", None) is None:
            return None
        try:
            out = str(client.resolve_position_side(logical) or "").strip()
        except Exception:
            return None
        return out or None

    async def _ensure_protective_stop(
        self,
        *,
        position_side: str,
        exchange_qty: float,
        stop_loss: float,
        protective_orders: list[dict[str, Any]] | None = None,
        restore_cooldown_s: float | None = None,
        force: bool = False,
    ) -> bool:
        if not self.client or self.dry_run:
            return True
        # Logical side drives SL direction; exchange positionSide may be BOTH in one-way mode.
        position_side_upper = str(position_side or "").upper()
        if position_side_upper in {"BUY"}:
            position_side_upper = "LONG"
        elif position_side_upper in {"SELL"}:
            position_side_upper = "SHORT"
        if position_side_upper not in {"LONG", "SHORT"}:
            return False
        exchange_position_side = self._exchange_position_side(position_side_upper)
        if not exchange_position_side:
            self._note_protective_skip(
                reason="POSITION_MODE_UNKNOWN",
                side=position_side_upper,
            )
            return False
        if exchange_qty <= 1e-12 or stop_loss <= 0:
            return False
        try:
            from engine.live.incident_sm import may_restore_protective
            ok_r, why_r = may_restore_protective(str(self.symbol or ""))
            if not ok_r:
                self._logger.warning("[%s] skip protective restore: %s", self.symbol, why_r)
                return False
        except Exception:
            pass
        try:
            live_pos = await self.client.get_position(self.symbol)
            live_amt = abs(float((live_pos or {}).get("positionAmt", 0.0) or 0.0))
        except Exception:
            live_amt = -1.0
        if live_amt == 0.0:
            self._logger.warning(
                "[%s] skip protective restore: exchange is flat",
                self.symbol,
            )
            return False
        if live_amt > 0:
            exchange_qty = min(float(exchange_qty), float(live_amt))
        orders = protective_orders if protective_orders is not None else await self._get_protective_orders()
        sl_side = "SELL" if position_side_upper == "LONG" else "BUY"
        stop_price_tol = 0.0
        try:
            if self.client:
                tick = float(await self.client.get_price_tick_size(self.symbol) or 0.0)
                if tick > 0:
                    try:
                        ticks = float(os.environ.get("PROTECTIVE_STOP_MATCH_TICK_TOL", "2") or 2)
                    except Exception:
                        ticks = 2.0
                    stop_price_tol = max(1e-8, float(tick) * max(1.0, float(ticks)))
                else:
                    try:
                        rel = float(os.environ.get("PROTECTIVE_STOP_MATCH_REL_TOL", "0.0003") or 0.0003)
                    except Exception:
                        rel = 0.0003
                    stop_price_tol = max(1e-8, abs(float(stop_loss)) * float(rel))
        except Exception:
            stop_price_tol = 0.0
        has_stop = self._has_matching_stop_order(
            orders,
            side=sl_side,
            position_side=exchange_position_side,
            stop_price=stop_loss,
            stop_price_tol=stop_price_tol,
            quantity=exchange_qty,
        )
        if has_stop:
            self._clear_protective_skip()
            return True
        cooldown_s = float(restore_cooldown_s if restore_cooldown_s is not None else float(os.environ.get("PROTECTIVE_RESTORE_COOLDOWN_S", "30") or 30))
        last_restore_ts = float(getattr(self, "_last_protective_restore_ts", 0.0) or 0.0)
        if (not force) and (time.time() - last_restore_ts) < cooldown_s:
            self._logger.warning(
                "[%s] Protective stop restore skipped by cooldown remaining=%.1fs",
                self.symbol,
                max(0.0, cooldown_s - (time.time() - last_restore_ts)),
            )
            return False
        stale_stops = []
        for o in orders:
            if not self._is_stop_like_order(o):
                continue
            order_side = str(o.get("side", "") or "").upper()
            order_position_side = str(o.get("positionSide", "") or "").upper()
            if order_side and order_side != str(sl_side).upper():
                continue
            if order_position_side and order_position_side not in {exchange_position_side, position_side_upper, "BOTH"}:
                continue
            stale_stops.append(o)
        if stale_stops:
            try:
                from engine.live.protection_slots import can_reserve_protection, reserve_protection_slot
                ok_slot, why_slot = can_reserve_protection(str(self.symbol or ""))
                if not ok_slot:
                    self._logger.error(
                        "[%s] overlap protect refused (keep old stop): %s",
                        self.symbol, why_slot,
                    )
                    return False
                reserve_protection_slot(str(self.symbol or ""))
            except Exception as _e:
                EXCEPTION_LOG.record("main.overlap_protect_reserve", _e)
        sl_coid = ""
        try:
            sl_coid = self._make_client_order_id("S")
        except Exception:
            sl_coid = ""
        try:
            cur_px = float(getattr(self.state, "last_price", 0.0) or 0.0)
            if cur_px > 0 and stop_loss > 0:
                try:
                    min_gap_pct = float(os.environ.get("PROTECTIVE_STOP_MIN_GAP_PCT", "0.002") or 0.002)
                except Exception:
                    min_gap_pct = 0.002
                min_gap_pct = max(0.0, float(min_gap_pct))
                if position_side_upper == "LONG":
                    max_stop = cur_px * (1.0 - min_gap_pct)
                    if stop_loss >= max_stop:
                        stop_loss = float(max_stop)
                else:
                    min_stop = cur_px * (1.0 + min_gap_pct)
                    if stop_loss <= min_stop:
                        stop_loss = float(min_stop)
                if stop_loss > 0:
                    try:
                        tick = float(await self.client.get_price_tick_size(self.symbol) or 0.0)
                    except Exception:
                        tick = 0.0
                    if tick > 0:
                        if position_side_upper == "LONG":
                            stop_loss = math.floor(float(stop_loss) / tick) * tick
                        else:
                            stop_loss = math.ceil(float(stop_loss) / tick) * tick
                        stop_loss = float(stop_loss)
        except Exception as _e:
            EXCEPTION_LOG.record("main.ensure_protective_stop_outer", _e)
        sl_order = await self.client.place_stop_market_order(
            symbol=self.symbol,
            side=sl_side,
            quantity=exchange_qty,
            stop_price=stop_loss,
            position_side=exchange_position_side,
            client_order_id=sl_coid,
        )
        sl_order = await self._reconcile_stop_result(
            sl_order,
            sl_side=sl_side,
            position_side=exchange_position_side,
            stop_price=float(stop_loss),
            client_order_id=sl_coid,
            context="ENSURE_PROTECTIVE_STOP",
        )
        if sl_order.error:
            self._logger.error(
                "[%s] Failed to restore protective STOP_MARKET order: %s",
                self.symbol,
                sl_order.error,
            )
            return False
        for o in stale_stops:
            order_id = int(o.get("orderId", 0) or 0)
            coid = str(o.get("clientOrderId", "") or "")
            algo_id = int(o.get("algoId", 0) or 0)
            client_algo_id = str(o.get("clientAlgoId", "") or "")
            try:
                if algo_id > 0 or client_algo_id:
                    await self.client.cancel_algo_order(
                        symbol=self.symbol,
                        algo_id=algo_id if algo_id > 0 else None,
                        client_algo_id=client_algo_id or None,
                    )
                else:
                    await self.client.cancel_order(
                        symbol=self.symbol,
                        order_id=order_id if order_id > 0 else None,
                        client_order_id=coid or None,
                    )
            except Exception as e:
                self._logger.warning("[%s] cancel stale protective stop after new ACK failed: %s", self.symbol, e)
        self._last_protective_restore_ts = time.time()
        self._last_stop_placed_ts = time.time()
        self._clear_protective_skip()
        self._logger.warning(
            "[%s] Protective STOP_MARKET restored: id=%s qty=%.8f stop=%.8f",
            self.symbol,
            sl_order.order_id,
            exchange_qty,
            stop_loss,
        )
        return True

    async def _release_orphan_stop_slots(
        self,
        *,
        agents: dict[str, Any] | None = None,
        book_authoritative: bool = True,
        now: float | None = None,
    ) -> int:
        """Cancel leftover algo/stop orders only after a live flat confirmation.

        A delayed exchange_positions snapshot is not enough (E4). Concurrent
        fill / newly placed SL / restart grace all skip cancel.
        """
        from engine.live.orphan_stops import should_cancel_orphan_protective
        from engine.live.order_intent import symbol_has_inflight_open
        from engine.live.position_caps import has_open_reservation

        if not book_authoritative:
            self._logger.warning("[%s] orphan stop sweep skipped: book not authoritative", self.symbol)
            return 0
        leftover_syms: set[str] = set()
        try:
            algos = await self.client.get_open_algo_orders()
        except Exception as e:
            self._logger.warning("[%s] list open algo orders failed: %s — skip orphan sweep", self.symbol, e)
            return 0
        for ao in algos or []:
            if not isinstance(ao, dict):
                continue
            sym = str(ao.get("symbol") or "").upper().strip()
            if sym:
                leftover_syms.add(sym)
        try:
            opens = await self.client.get_open_orders()
        except Exception as e:
            self._logger.warning("[%s] list open orders failed: %s — skip orphan sweep", self.symbol, e)
            return 0
        for oo in opens or []:
            if not isinstance(oo, dict):
                continue
            if not self._is_stop_like_order(oo):
                continue
            sym = str(oo.get("symbol") or "").upper().strip()
            if sym:
                leftover_syms.add(sym)
        cancelled = 0
        ts = float(now if now is not None else time.time())
        agent_map = agents if agents is not None else {}
        for sym in sorted(leftover_syms):
            ag = agent_map.get(sym)
            live_qty: float | None
            try:
                pos = await self.client.get_position(sym)
                live_qty = abs(float((pos or {}).get("positionAmt", 0.0) or 0.0)) if pos else 0.0
            except Exception as e:
                self._logger.warning("[%s] orphan sweep get_position(%s) failed: %s", self.symbol, sym, e)
                live_qty = None
            local_open = False
            fill_ts = 0.0
            stop_ts = 0.0
            if ag is not None:
                try:
                    local_open = bool(getattr(getattr(ag, "state", None), "position_open", False))
                    tr = getattr(ag, "trader", None)
                    if getattr(tr, "_position", None) is not None:
                        local_open = True
                except Exception:
                    local_open = True
                fill_ts = float(getattr(ag, "_last_open_fill_ts", 0.0) or 0.0)
                stop_ts = float(getattr(ag, "_last_stop_placed_ts", 0.0) or 0.0)
            reserved = False
            try:
                reserved = bool(has_open_reservation(sym))
            except Exception:
                reserved = True
            inflight = False
            try:
                inflight = bool(symbol_has_inflight_open(sym))
            except Exception:
                inflight = True
            ok_cancel, why = should_cancel_orphan_protective(
                book_authoritative=True,
                exchange_qty=live_qty,
                local_position_open=local_open,
                last_open_fill_ts=fill_ts,
                last_stop_placed_ts=stop_ts,
                has_reservation=reserved,
                inflight_open=inflight,
                now=ts,
            )
            if not ok_cancel:
                self._logger.info(
                    "[%s] orphan sweep keep %s reason=%s",
                    self.symbol,
                    sym,
                    why,
                )
                continue
            try:
                await self.client.cancel_all_orders(sym)
                cancelled += 1
                self._logger.warning("[%s] cancelled leftover orders on flat symbol %s", self.symbol, sym)
            except Exception as e:
                self._logger.warning("[%s] cancel leftover orders on %s failed: %s", self.symbol, sym, e)
        return cancelled

    async def _cleanup_residual_protective_orders(self, *, context: str, expect_position_open: bool) -> None:
        try:
            pos = await self.client.get_position(self.symbol)
            protective_orders = await self._get_protective_orders()
            has_position = bool(pos and abs(float(pos.get("positionAmt", 0.0) or 0.0)) > 1e-12)
            max_protective = int(float(os.environ.get("MAX_PROTECTIVE_ORDERS_PER_SYMBOL", "40") or 40))
            excessive_protective = bool(max_protective > 0 and len(protective_orders) > max_protective)
            if not protective_orders:
                self.state.position_open = has_position
                if not has_position:
                    self.state.entry_price = 0.0
                    self.state.unrealized_pnl = 0.0
                return
            if expect_position_open and has_position and not excessive_protective:
                self._logger.info(
                    "[%s] Protective-order check after %s: %d active protective orders kept with live position.",
                    self.symbol,
                    context,
                    len(protective_orders),
                )
                self.state.position_open = True
                self.state.entry_price = float(pos.get("entryPrice", self.state.entry_price) or self.state.entry_price)
                self.state.unrealized_pnl = float(pos.get("unRealizedProfit", 0) or 0.0)
                return
            self._logger.warning(
                "[%s] Residual protective orders detected after %s: count=%d exchange_position_open=%s. Forcing cleanup.",
                self.symbol,
                context,
                len(protective_orders),
                has_position,
            )
            if not has_position:
                # One flat read is not proof: a stale read must not strip a live position's stop.
                pos2 = await self.client.get_position(self.symbol)
                if pos2 and abs(float(pos2.get("positionAmt", 0.0) or 0.0)) > 1e-12:
                    self._logger.warning(
                        "[%s] cleanup after %s: flat read not confirmed by re-read; protective orders kept",
                        self.symbol,
                        context,
                    )
                    self.state.position_open = True
                    return
                await self._cancel_orders(context=context, scope="protective_only")
                pos_after = await self.client.get_position(self.symbol)
            else:
                # Live position: place the replacement first, retire the old set only after its ACK.
                pos_after = pos
            has_position_after = bool(pos_after and abs(float(pos_after.get("positionAmt", 0.0) or 0.0)) > 1e-12)
            if has_position_after and pos_after:
                try:
                    amt = float(pos_after.get("positionAmt", 0.0) or 0.0)
                    qty = abs(amt)
                    entry_price = float(pos_after.get("entryPrice", 0.0) or 0.0)
                    position_side = str(pos_after.get("positionSide", "BOTH") or "BOTH").upper()
                    if position_side == "BOTH":
                        position_side = "LONG" if amt > 0 else "SHORT"
                    close_side = "SELL" if amt > 0 else "BUY"
                    stop_loss = 0.0
                    try:
                        p0 = getattr(self.trader, "_position", None)
                        stop_loss = float(getattr(p0, "stop_loss", 0.0) or 0.0) if p0 else 0.0
                    except Exception:
                        stop_loss = 0.0
                    if stop_loss <= 0 and entry_price > 0 and self.leverage > 0:
                        evt_side = "LONG" if amt > 0 else "SHORT"
                        zl_sl, _, _ = self._calc_dynamic_zero_liq_stop(entry_price, evt_side, self.leverage)
                        stop_loss = float(zl_sl)
                    if qty > 0 and stop_loss > 0:
                        sl_coid = ""
                        try:
                            sl_coid = self._make_client_order_id("S")
                        except Exception:
                            sl_coid = ""
                        sl_order = await self.client.place_stop_market_order(
                            symbol=self.symbol,
                            side=close_side,
                            quantity=qty,
                            stop_price=stop_loss,
                            position_side=position_side,
                            client_order_id=sl_coid,
                        )
                        sl_order = await self._reconcile_stop_result(
                            sl_order,
                            sl_side=close_side,
                            position_side=position_side,
                            stop_price=float(stop_loss),
                            client_order_id=sl_coid,
                            context="CLEANUP_RESTORE_SL",
                        )
                        if sl_order.error:
                            self._logger.error("[%s] Protective-order restore after cleanup failed: %s", self.symbol, sl_order.error)
                        else:
                            self._logger.warning(
                                "[%s] Protective-order restored after cleanup: id=%s qty=%.8f stop=%.8f",
                                self.symbol,
                                sl_order.order_id,
                                qty,
                                stop_loss,
                            )
                            if has_position:
                                from engine.live.exec_safety import stops_to_retire_after_ack

                                for old in stops_to_retire_after_ack(
                                    protective_orders,
                                    new_order_id=int(getattr(sl_order, "order_id", 0) or 0),
                                    new_client_id=str(sl_coid or ""),
                                ):
                                    await self._cancel_one_protective(old, context=f"{context}_RETIRE")
                except Exception as e:
                    self._logger.warning("[%s] Protective-order restore after cleanup failed: %s", self.symbol, e)
            protective_after = await self._get_protective_orders()
            if protective_after and not has_position_after:
                self._logger.error(
                    "[%s] Protective-order cleanup incomplete after %s: remaining=%d",
                    self.symbol,
                    context,
                    len(protective_after),
                )
            self.state.position_open = has_position_after
            if has_position_after and pos_after:
                self.state.entry_price = float(pos_after.get("entryPrice", self.state.entry_price) or self.state.entry_price)
                self.state.unrealized_pnl = float(pos_after.get("unRealizedProfit", 0) or 0.0)
            else:
                self.state.entry_price = 0.0
                self.state.unrealized_pnl = 0.0
        except Exception as e:
            self._logger.warning("[%s] Protective-order cleanup check failed after %s: %s", self.symbol, context, e)

    def _calc_dynamic_zero_liq_stop(self, entry_price: float, side: str, leverage: float | None = None) -> tuple[float, float, float]:
        effective_leverage = float(leverage or self.leverage or 0.0)
        margin_loss_cap = self.trader.get_current_max_loss_pct(effective_leverage if effective_leverage > 0 else None)
        side_upper = str(side or "").upper()
        side_enum = Side.LONG if side_upper == "LONG" else Side.SHORT
        stop_price = self.trader.get_dynamic_stop_limit(
            float(entry_price),
            side_enum,
            effective_leverage if effective_leverage > 0 else None,
        )
        distance = abs(float(entry_price) - float(stop_price))
        return float(stop_price), float(distance), float(margin_loss_cap)

    async def bootstrap_existing_exchange_position(
        self,
        pos_info: dict[str, Any] | None = None,
        *,
        restore_protection: bool = True,
    ) -> None:
        if not self.client or self.dry_run:
            return
        _parity = str(os.environ.get("V5_STRATEGY_PARITY_MODE", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
        if pos_info is None:
            try:
                pos_info = await self.client.get_position(self.symbol)
            except Exception:
                pos_info = None
        if not pos_info:
            return
        try:
            pos_amt = float(pos_info.get("positionAmt", 0.0) or 0.0)
        except Exception:
            pos_amt = 0.0
        if abs(pos_amt) <= 0.0:
            return

        # Optional clean-slate only when explicitly requested. Default: adopt —
        # live/demo restarts carry the system's own open positions, not true orphans.
        close_on_parity = str(os.environ.get("V5_PARITY_CLOSE_EXCHANGE_POSITIONS", "0") or "0").strip().lower() in {
            "1", "true", "yes", "y", "on",
        }
        if _parity and close_on_parity:
            self._logger.warning(
                "[%s] Parity clean-slate: closing exchange position qty=%.8f (V5_PARITY_CLOSE_EXCHANGE_POSITIONS=1)",
                self.symbol, pos_amt,
            )
            try:
                close_coid = f"V5C_ORPHAN_{self.symbol}_{int(time.time()*1000)}"[:36]
                sent = await self._guarded_close(
                    side="LONG" if pos_amt > 0 else "SHORT", reason="PARITY_CLEAN_SLATE", coid=close_coid
                )
                res = sent.result
                err = None if sent.sent else (sent.why or "no_result")
                if err:
                    self._logger.error("[%s] Failed to close exchange position: %s", self.symbol, err)
                else:
                    self._logger.info("[%s] Exchange position closed for parity clean-slate", self.symbol)
            except Exception as e:
                self._logger.error("[%s] Failed to close exchange position: %s", self.symbol, e)
            return
        try:
            entry_price = float(pos_info.get("entryPrice", 0.0) or 0.0)
        except Exception:
            entry_price = 0.0
        if entry_price <= 0.0:
            return
        try:
            lev = int(float(pos_info.get("leverage", self.leverage or DEFAULT_LEVERAGE) or (self.leverage or DEFAULT_LEVERAGE)))
        except Exception:
            lev = int(self.leverage or DEFAULT_LEVERAGE)
        try:
            mark_price = float(pos_info.get("markPrice", 0.0) or 0.0)
        except Exception:
            mark_price = 0.0
        side_enum = Side.LONG if pos_amt > 0.0 else Side.SHORT
        persisted_best_gain_pct = 0.0
        prev_stop_loss = 0.0
        try:
            st = getattr(self.state_writer, "_state", None) if self.state_writer else None
            snap = (getattr(st, "agents", None) or {}).get(str(self.symbol or "")) if st is not None else None
            v5s = getattr(snap, "v5_state", None) if snap is not None else None
            v5s = dict(v5s or {}) if isinstance(v5s, dict) else {}
            p0 = v5s.get("position") or {}
            p_side = str(p0.get("side", "") or "").upper()
            p_ep = float(p0.get("entry_price", 0.0) or 0.0)
            if p_side and p_ep > 0.0 and float(entry_price) > 0.0:
                same_side = (p_side == "LONG" and side_enum == Side.LONG) or (p_side == "SHORT" and side_enum == Side.SHORT)
                rel = abs(float(p_ep) - float(entry_price)) / float(entry_price)
                if same_side and rel <= 0.01:
                    persisted_best_gain_pct = float(p0.get("best_gain_pct", 0.0) or 0.0)
                    prev_stop_loss = float(p0.get("stop_loss", 0.0) or 0.0)
        except Exception:
            persisted_best_gain_pct = 0.0
            prev_stop_loss = 0.0
        entry_bar_ts_ms = 0
        try:
            st = getattr(self.state_writer, "_state", None) if self.state_writer else None
            evs = list(getattr(st, "execution_events", []) or []) if st is not None else []
            for e in reversed(evs[-5000:]):
                if str(e.get("symbol", "") or "") != str(self.symbol or ""):
                    continue
                if str(e.get("event", "") or "") != "ORDER_FILLED":
                    continue
                if "market_open" not in str(e.get("reason", "") or ""):
                    continue
                bt = int(e.get("bar_ts_ms", 0) or 0)
                if bt > 0:
                    entry_bar_ts_ms = bt
                    break
        except Exception:
            entry_bar_ts_ms = 0
        best_gain_frac = 0.0
        if entry_bar_ts_ms > 0:
            try:
                for k in list(self._init_klines_3m or []):
                    ts0 = int(k.get("timestamp", k.get("t", 0)) or 0)
                    if ts0 < int(entry_bar_ts_ms):
                        continue
                    hi = float(k.get("high", k.get("h", 0.0)) or 0.0)
                    lo = float(k.get("low", k.get("l", 0.0)) or 0.0)
                    if side_enum == Side.LONG:
                        g = (hi - entry_price) / entry_price if entry_price > 0 else 0.0
                    else:
                        g = (entry_price - lo) / entry_price if entry_price > 0 else 0.0
                    if g > best_gain_frac:
                        best_gain_frac = float(g)
            except Exception:
                best_gain_frac = 0.0
        # Prefer exchange updateTime (ms) over wall clock — avoids BOOT flash hold_m≈0
        adopt_entry_ts = time.time()
        try:
            ut = float(pos_info.get("updateTime", 0.0) or 0.0)
            if ut > 1_000_000_000_000:
                ut = ut / 1000.0
            if ut > 1_000_000_000:
                adopt_entry_ts = ut
        except Exception:
            pass
        if entry_bar_ts_ms and entry_bar_ts_ms > 0:
            try:
                adopt_entry_ts = min(adopt_entry_ts, float(entry_bar_ts_ms) / 1000.0)
            except Exception:
                pass
        try:
            _prov = None
            try:
                st = self.get_status() if hasattr(self, "get_status") else {}
                loc = ((st or {}).get("v5_state") or {}).get("position") or {}
                _prov = loc if isinstance(loc, dict) else None
            except Exception:
                _prov = None
            self.trader.adopt_exchange_position(
                side=side_enum,
                entry_price=float(entry_price),
                quantity=float(abs(pos_amt)),
                leverage=int(lev),
                entry_time=float(adopt_entry_ts),
                mark_price=float(mark_price) if mark_price > 0 else None,
                provenance=_prov,
            )
            pos = getattr(self.trader, "_position", None)
            origin = str(getattr(pos, "origin_engine", "") or "").upper().strip() if pos is not None else ""
            if pos is not None and origin not in {"MR", "TREND"}:
                pos.origin_engine = "MANUAL_CUSTODY"
                pos.manual_custody = True
        except Exception as _e:
            EXCEPTION_LOG.record("main.bootstrap_state_update", _e)
        try:
            pos = getattr(self.trader, "_position", None)
            if pos is not None:
                self.trader.apply_adopted_best_gain(
                    kline_price_frac=float(best_gain_frac or 0.0),
                    persisted_best_gain_pct=float(persisted_best_gain_pct or 0.0),
                    mark_price=float(mark_price or 0.0),
                )
            if pos is not None and float(prev_stop_loss or 0.0) > 0.0:
                if side_enum == Side.LONG:
                    pos.stop_loss = max(float(getattr(pos, "stop_loss", 0.0) or 0.0), float(prev_stop_loss))
                else:
                    cur_sl = float(getattr(pos, "stop_loss", 0.0) or 0.0)
                    pos.stop_loss = float(prev_stop_loss) if cur_sl <= 0.0 else min(cur_sl, float(prev_stop_loss))
        except Exception as _e:
            EXCEPTION_LOG.record("main.bootstrap_stop_loss_update", _e)
        try:
            self.state.position_open = True
            self.state.entry_price = float(entry_price)
            self.state.unrealized_pnl = float(pos_info.get("unRealizedProfit", 0.0) or 0.0)
            self._last_open_fill_ts = float(adopt_entry_ts)
            self._last_open_fill_price = float(entry_price)
            self._last_open_fill_qty = float(abs(pos_amt))
            if not str(getattr(self, "_last_open_client_order_id", "") or "").strip():
                self._last_open_client_order_id = f"BOOT_{int(adopt_entry_ts)}_{self.symbol[:6]}"
        except Exception as _e:
            EXCEPTION_LOG.record("main.bootstrap_last_open_fill_qty", _e)

        if not restore_protection:
            return

        # Always restore protective stops after adopt — even in pure-executor /
        # tradechain-risk-disabled mode (strategy exits still need exchange SL).
        pos = getattr(self.trader, "_position", None)
        stop_price = float(getattr(pos, "stop_loss", 0.0) or 0.0) if pos is not None else 0.0
        if stop_price <= 0.0:
            return
        qty = float(abs(pos_amt))
        if qty <= 0.0:
            return
        try:
            protective = await self._get_protective_orders()
        except Exception as e:
            self._logger.warning("[%s] Bootstrap protective fetch UNKNOWN: %s", self.symbol, e)
            return
        logical_side = "LONG" if side_enum == Side.LONG else "SHORT"
        try:
            protected = await self._ensure_protective_stop(
                position_side=logical_side,
                exchange_qty=float(qty),
                stop_loss=float(stop_price),
                protective_orders=protective,
                restore_cooldown_s=0.0,
                force=True,
            )
        except Exception as e:
            protected = False
            self._record_execution_event(
                stage="bootstrap",
                event="STOP_FAILED",
                reason=str(e),
                side=logical_side,
                payload={"stop_price": float(stop_price), "entry_price": float(entry_price), "leverage": int(lev)},
            )
        if not protected:
            self._logger.error(
                "[%s] Bootstrap adoption left position without confirmed protective stop; heartbeat will retry",
                self.symbol,
            )
            return
        self._record_execution_event(
            stage="bootstrap",
            event="STOP_PLACED",
            reason="bootstrap_existing_position",
            side=logical_side,
            payload={"stop_price": float(stop_price), "entry_price": float(entry_price), "leverage": int(lev)},
        )

    async def initialize(
        self,
        historical_klines: list[dict],
        trend_klines_1h: list[dict] | None = None,
        htf_klines_4h: list[dict] | None = None,
    ) -> None:
        """Initialize by feeding historical klines into V4LiveTrader."""
        self._logger.info("[%s] Initializing V5 agent", self.symbol)

        if historical_klines:
            try:
                lim = self._history_kline_limit()
                self._init_klines_3m = [dict(k) for k in list(historical_klines)[-lim:]]
            except Exception:
                self._init_klines_3m = []
            try:
                self._init_klines_4h = [dict(k) for k in list(htf_klines_4h or [])]
            except Exception:
                self._init_klines_4h = []
            last_bar = self._kline_to_bar(historical_klines[-1])
            self.state.last_price = last_bar.close
            self.state.prev_price = last_bar.close
            try:
                self._last_closed_kline_start_ms = int(historical_klines[-1].get("timestamp", 0) or 0)
            except Exception:
                self._last_closed_kline_start_ms = 0

        # Relative-strength ranking needs the same closed-bar history as the
        # indicators. Without this explicit seed, a restart leaves every coin
        # UNKNOWN for four hours even though 1500 warmup bars are available.
        try:
            from engine.orthogonal.relative_strength import seed_history
            from engine.orthogonal.runtime import get_runtime

            state_dir = Path(getattr(self.state_writer, "_dir", DASHBOARD_STATE_DIR))
            ortho_rt = get_runtime()
            ortho_rt.load(state_dir)
            rs_bars = []
            for row in list(historical_klines)[-160:]:
                ts = int(row.get("timestamp", row.get("t", 0)) or 0)
                close = float(row.get("close", row.get("c", 0.0)) or 0.0)
                if ts > 0 and close > 0:
                    rs_bars.append((ts, close))
            seeded = seed_history(str(self.symbol or ""), rs_bars)
            if seeded:
                ortho_rt.save(state_dir)
        except Exception as _e:
            EXCEPTION_LOG.record("main.initialize_relative_strength_seed", _e)

        # Feed historical klines (indicator + HTF warmup; no strategy opens)
        warmup_failed = False
        self.trader._bar_idx = 0
        try:
            self._trend_cont.reset(reason="init")
        except Exception:
            pass
        try:
            if htf_klines_4h and historical_klines:
                last_3m_ts = int(
                    historical_klines[-1].get(
                        "timestamp", historical_klines[-1].get("t", 0)
                    )
                    or 0
                )
                self.trader._htf.seed_from_native_4h(
                    htf_klines_4h,
                    completed_through_ms=last_3m_ts + 180_000,
                )
        except Exception as _e:
            warmup_failed = True
            EXCEPTION_LOG.record("main.initialize_native_4h_warmup", _e)
        for kline in historical_klines:
            kk = dict(kline)
            if "feed_source" not in kk:
                kk["feed_source"] = "rest_init"
            bar = self._kline_to_bar(kk)
            self._record_live_feed_bar(kk, bar)
            try:
                self._warmup_feed_indicator_bar(
                    self.trader,
                    bar,
                    feed_btc=str(getattr(self.trader, "coin", "") or "").upper() == "BTC",
                )
                self._seed_trend_continuation_bar(bar)
            except Exception as _e:
                warmup_failed = True
                try:
                    if not bool(getattr(self, "_warmup_err_logged", False)):
                        setattr(self, "_warmup_err_logged", True)
                        self._logger.exception("[%s] Warmup feed error", self.symbol)
                except Exception as _e2:
                    EXCEPTION_LOG.record("main.initialize_warmup_log_err", _e2)
                EXCEPTION_LOG.record("main.initialize_warmup_failed", _e)
                continue

        if warmup_failed:
            try:
                self._logger.warning("[%s] Warmup indicator-only feed encountered errors; trading logic was not executed during warmup.", self.symbol)
            except Exception as _e:
                EXCEPTION_LOG.record("main.initialize_warmup_log", _e)

        try:
            snap = self.trader._htf.snapshot()
            self._logger.info(
                "[%s] HTF warmup: n_3m=%s n_4h=%s native_4h=%s ema200_ready=%s ready=%s ready_72h=%s struct=%s",
                self.symbol,
                int(getattr(snap, "n_3m", 0) or 0),
                int(getattr(snap, "n_4h", 0) or 0),
                int(getattr(snap, "native_4h_seeded", 0) or 0),
                bool(getattr(snap, "ema200_ready", False)),
                bool(getattr(snap, "ready", False)),
                bool(getattr(snap, "ready_72h", False)),
                str(getattr(snap, "structure", "") or ""),
            )
        except Exception:
            pass

        if trend_klines_1h:
            trend_bars = [self._kline_to_bar(kline) for kline in trend_klines_1h]
            self.trader.seed_trend_bars_1h(trend_bars)

        self._historical_loaded = True
        self._live_closed_bars = 0
        try:
            setattr(self.trader, "_live_closed_bars", 0)
        except Exception:
            pass
        try:
            from engine.live.confirm_queue import configure as _cq_cfg, restore_into_trader
            _cq_cfg(getattr(self.state_writer, "_dir", None))
            restore_into_trader(
                self.trader,
                symbol=str(self.symbol or ""),
                last_completed_bar_ts_ms=int(getattr(self, "_last_closed_kline_start_ms", 0) or 0),
            )
            from engine.live.confirm_queue import inflight_items, mark_consumed
            for it in inflight_items(str(self.symbol or "")):
                st = str(it.get("status") or "").upper()
                sid = str(it.get("signal_id") or "")
                self._logger.warning(
                    "[%s] confirm_queue inflight status=%s signal_id=%s coid=%s — skip _try_open",
                    self.symbol, st, sid, it.get("client_order_id"),
                )
                if st == "FILLED":
                    mark_consumed(sid, reason="RESTART_ALREADY_FILLED", client_order_id=str(it.get("client_order_id") or ""))
        except Exception as _e:
            EXCEPTION_LOG.record("main.initialize_confirm_queue_restore", _e)
        try:
            st = getattr(self._trend_cont, "state", None)
            self._logger.info(
                "[%s] Trend FSM seeded stage=%s side=%s reason=%s",
                self.symbol,
                str(getattr(st, "stage", "") or "IDLE"),
                str(getattr(st, "side", "") or ""),
                str(getattr(st, "last_reason", "") or ""),
            )
        except Exception:
            pass
        self._logger.info(
            "[%s] Initialized with %d historical bars, %d trend 1h bars, %d native 4h bars, ready=%s",
            self.symbol,
            len(historical_klines),
            len(trend_klines_1h or []),
            len(htf_klines_4h or []),
            self.trader.bar_count > 0,
        )

    @property
    def is_ready(self) -> bool:
        return self._historical_loaded

    def _kline_to_bar(self, kline: dict) -> Bar:
        """Convert Binance kline dict to V4 Bar."""
        return Bar(
            timestamp=str(kline.get("timestamp", kline.get("t", 0))),
            open=float(kline.get("open", kline.get("o", 0))),
            high=float(kline.get("high", kline.get("h", 0))),
            low=float(kline.get("low", kline.get("l", 0))),
            close=float(kline.get("close", kline.get("c", 0))),
            volume=kline_base_volume(kline),
        )

    @staticmethod
    def _history_kline_limit() -> int:
        from engine.run_env_snapshot import history_klines_limit

        return history_klines_limit(1500)

    @staticmethod
    def _trend_min_live_bars_after_init() -> int:
        try:
            n = int(float(os.environ.get("V5_TREND_MIN_LIVE_BARS_AFTER_INIT", "5") or 5))
        except (TypeError, ValueError):
            n = 5
        return max(0, n)

    def _release_trend_if_rejected(self, evt: TradeEvent, reason: str = "") -> None:
        if str(getattr(evt, "engine_source", "") or "").upper().strip() != "TREND":
            return
        try:
            self._trend_cont.release_unfilled(reason=reason or "open_rejected")
        except Exception:
            pass

    @staticmethod
    def _warmup_feed_indicator_bar(trader: Any, bar: Bar, *, feed_btc: bool = False) -> None:
        """Indicator-only warmup: mirrors trader.on_bar HTF/EMA path without opens."""
        trader._bar_idx += 1
        try:
            trader._cur_ts_ms = int(getattr(bar, "timestamp", 0) or 0)
        except Exception:
            trader._cur_ts_ms = 0
        trader._cur_price = float(getattr(bar, "close", 0.0) or 0.0)
        trader._cur_volume = float(getattr(bar, "volume", 0.0) or 0.0)
        trader._update_trend_history(bar)
        trader._update_ema(float(getattr(bar, "close", 0.0) or 0.0))
        trader._update_indicators(bar)
        trader._update_shadow_decision_chain(bar)
        try:
            trader._htf.on_bar(
                timestamp=getattr(bar, "timestamp", 0),
                open_=float(bar.open),
                high=float(bar.high),
                low=float(bar.low),
                close=float(bar.close),
                volume=float(bar.volume),
            )
        except Exception:
            pass
        if feed_btc and str(getattr(trader, "coin", "") or "").upper() == "BTC":
            try:
                BTCDirectionManager.update_position("NONE")
                BTCDirectionManager.update(
                    omega=float(getattr(trader, "_cur_omega", 0.0) or 0.0),
                    vol_ratio=float(getattr(trader, "_cur_vol_ratio", 0.0) or 0.0),
                    price=float(getattr(trader, "_cur_price", 0.0) or 0.0),
                    turnover_3m=float(getattr(trader, "_cur_turnover_3m", 0.0) or 0.0),
                    h_max_4h=float(getattr(trader, "_cur_h_max_4h", 0.0) or 0.0),
                    l_min_4h=float(getattr(trader, "_cur_l_min_4h", 0.0) or 0.0),
                    ema_200=float(getattr(trader, "_ema_200", 0.0) or 0.0),
                    ema_50=float(getattr(trader, "_ema_50", 0.0) or 0.0),
                    timestamp=float(int(getattr(bar, "timestamp", 0) or 0)) / 1000.0,
                )
            except Exception as _e:
                EXCEPTION_LOG.record("main.warmup_feed_btc", _e)

    def _seed_trend_continuation_bar(self, bar: Bar) -> None:
        """Replay history into the TREND FSM without firing or burning residency."""
        atr = float(getattr(self.trader, "_cur_atr", 0.0) or 0.0)
        if atr != atr or atr <= 0:
            return
        ema50 = float(getattr(self.trader, "_ema_50", 0.0) or 0.0)
        ema200 = float(getattr(self.trader, "_ema_200", 0.0) or 0.0)
        vol_ratio = float(getattr(self.trader, "_cur_vol_ratio", 1.0) or 1.0)
        if vol_ratio != vol_ratio:
            vol_ratio = 1.0
        snap = None
        try:
            snap = getattr(self.trader, "_htf", None)
            snap = snap.snapshot() if snap is not None else None
        except Exception:
            snap = None
        decision = getattr(self.trader, "_router_decision", None)
        regime = str(getattr(decision, "regime", "") or "")
        try:
            from engine.live.btc_observer import current_bias
            bb = str(current_bias() or BTCDirectionManager.get_trend_bias() or "FLAT")
        except Exception:
            bb = str(BTCDirectionManager.get_trend_bias() or "FLAT")
        try:
            self._trend_cont.on_bar(
                regime=regime,
                bar_idx=int(getattr(self.trader, "_bar_idx", 0) or 0),
                open_=float(bar.open),
                high=float(bar.high),
                low=float(bar.low),
                close=float(bar.close),
                ema50=ema50,
                ema200=ema200,
                atr=atr,
                vol_ratio=vol_ratio,
                htf_ema20=float(getattr(snap, "ema20_4h", 0.0) or 0.0) if snap is not None else 0.0,
                htf_ema50=float(getattr(snap, "ema50_4h", 0.0) or 0.0) if snap is not None else 0.0,
                htf_atr=float(getattr(snap, "atr_4h", 0.0) or 0.0) if snap is not None else 0.0,
                btc_bias=bb,
                symbol=str(self.symbol or ""),
                seed=True,
            )
        except Exception as _e:
            EXCEPTION_LOG.record("main.seed_trend_continuation", _e)

    def _record_live_feed_bar(self, kline: dict, bar: Bar) -> None:
        """Record the closed bar that fed trader.on_bar(). Writes to TWO destinations:

        1) Legacy capture path (V5_LIVE_FEED_RECORD_DIR), if set — back-compat.
        2) Daily Track-A recording (default ON; disable via V5_LIVE_INPUT_RECORDING=0).
           Path:    outputs/live_input_recording/<UTC_DATE>/<SYMBOL>.jsonl
           Fields:  received_ts / kline_start_ms / kline_close_ms / OHLCV / turnover /
                    is_closed / source / raw_payload
           per docs/STRATEGY_CHAIN_CONTRACT.md §2.1.

        Recording is OBSERVABILITY ONLY. Any IO failure is swallowed; never blocks trading.
        """
        try:
            ts_ms = int(kline.get("timestamp", kline.get("t", 0)) or 0)
        except Exception:
            ts_ms = 0
        if ts_ms <= 0:
            return

        # --- (1) Legacy recording (back-compat) ---
        p = self._live_feed_record_path
        if p is not None:
            try:
                payload_legacy = {
                    "event_type": "bar",
                    "symbol": str(self.symbol or "").upper(),
                    "timestamp": int(ts_ms),
                    "open": float(bar.open),
                    "high": float(bar.high),
                    "low": float(bar.low),
                    "close": float(bar.close),
                    "volume": float(bar.volume),
                    "close_time": int(kline.get("close_time", 0) or 0),
                    "source": str(kline.get("feed_source") or kline.get("_source") or "ws"),
                }
                with open(p, "a", encoding="utf-8") as f:
                    f.write(json.dumps(payload_legacy, ensure_ascii=False) + "\n")
            except Exception as _e:
                EXCEPTION_LOG.record("main.record_live_feed_legacy", _e)

        # --- (2) Daily Track-A recording (STRATEGY_CHAIN_CONTRACT §2.1) ---
        flag = str(os.environ.get("V5_LIVE_INPUT_RECORDING", "1") or "1").strip().lower()
        if flag in {"0", "false", "no", "off"}:
            return
        try:
            utc_date = time.strftime("%Y-%m-%d", time.gmtime(ts_ms / 1000.0))
            sym_upper = str(self.symbol or "").upper()
            override_dir = str(os.environ.get("V5_LIVE_INPUT_RECORDING_DIR", "") or "").strip()
            if override_dir:
                rec_root = Path(override_dir)
                if not rec_root.is_absolute():
                    rec_root = Path(__file__).resolve().parent / rec_root
            else:
                rec_root = Path(__file__).resolve().parent / "outputs" / "live_input_recording"
            target = rec_root / utc_date / f"{sym_upper}.jsonl"
            target.parent.mkdir(parents=True, exist_ok=True)
            payload_daily = {
                "received_ts": int(time.time() * 1000),
                "kline_start_ms": int(ts_ms),
                "kline_close_ms": int(kline.get("close_time", 0) or 0),
                "symbol": sym_upper,
                "open": float(bar.open),
                "high": float(bar.high),
                "low": float(bar.low),
                "close": float(bar.close),
                "volume": float(bar.volume),
                "turnover": float(kline.get("quote_volume", kline.get("q", 0)) or 0),
                "is_closed": True,
                "source": str(kline.get("feed_source") or kline.get("_source") or "ws"),
                "raw_payload": kline,
            }
            with open(target, "a", encoding="utf-8") as f:
                f.write(json.dumps(payload_daily, ensure_ascii=False, default=str) + "\n")
        except Exception as _e:
            try:
                logger.warning("[%s] live_input_recording write failed: %s", self.symbol, _e)
            except Exception as _e:
                EXCEPTION_LOG.record("main.record_live_feed_write", _e)

    async def on_kline(self, symbol: str, kline: dict) -> None:
        """Process a new kline bar from WebSocket (serialized per-agent).

        并发安全: WS 回调 / heartbeat 兜底轮询 / REST 轮询 / gap 回填递归
        四个入口可能并发进入, 用 per-agent Lock 串行化, 避免 trader 状态竞态.
        gap 回填通过内部 _on_kline_impl 直接调用 (已在锁内, 不死锁).
        """
        async with self._kline_lock:
            await self._on_kline_impl(symbol, kline)

    async def _on_kline_impl(self, symbol: str, kline: dict) -> None:
        """实际 kline 处理逻辑 (调用者须已持有 _kline_lock)."""
        if symbol.upper() != self.symbol:
            return
        self._ws_last_msg_ts = time.time()

        is_closed = kline.get("is_closed", False)
        if not is_closed:
            # Just update price for monitoring
            new_price = float(kline.get("close", kline.get("c", 0)))
            # Calculate price change from previous close to current price
            if self.state.prev_price > 0:
                self.state.price_change_percent = ((new_price - self.state.prev_price) / self.state.prev_price) * 100
                self._logger.debug("[%s] Price updated: %.2f -> %.2f (change: %.2f%%)", self.symbol, self.state.prev_price, new_price, self.state.price_change_percent)
            else:
                self._logger.debug("[%s] Initial price set: %.2f", self.symbol, new_price)
            self.state.last_price = new_price
            return

        # Process closed bar through V4LiveTrader (V5 logic)
        ts_ms = 0
        try:
            ts_ms = int(kline.get("timestamp", kline.get("t", 0)) or 0)
        except Exception:
            ts_ms = 0
        try:
            close_ms = int(kline.get("close_time", kline.get("T", 0)) or 0)
            if close_ms <= 0 and ts_ms > 0:
                close_ms = int(ts_ms) + int(self._kline_interval_ms) - 1
            self._ws_last_closed_close_time_ms = int(close_ms or 0)
        except Exception as _e:
            EXCEPTION_LOG.record("main.on_kline_ws_close_time", _e)
        last_ms = int(self._last_closed_kline_start_ms or 0)
        if ts_ms and last_ms:
            if ts_ms == last_ms:
                self._ws_dup_count += 1
                self._ws_last_anomaly_ts = time.time()
                return
            if ts_ms < last_ms:
                self._ws_late_count += 1
                self._ws_last_anomaly_ts = time.time()
                self._logger.warning(
                    "[%s] WS late/out-of-order closed kline dropped: ts_ms=%d < last_ms=%d",
                    self.symbol,
                    ts_ms,
                    last_ms,
                )
                return
            expected = last_ms + self._kline_interval_ms
            if ts_ms > expected:
                gap_bars = max(0, int((ts_ms - expected) // self._kline_interval_ms))
                self._ws_gap_count += 1
                self._ws_gap_bars_total += gap_bars
                self._ws_last_gap_bars = gap_bars
                self._ws_last_gap_from_ms = expected
                self._ws_last_gap_to_ms = ts_ms
                self._ws_last_anomaly_ts = time.time()
                self._logger.warning(
                    "[%s] WS gap detected: last_ms=%d expected=%d got=%d gap_bars=%d",
                    self.symbol,
                    last_ms,
                    expected,
                    ts_ms,
                    gap_bars,
                )
                try:
                    if (not self.dry_run) and gap_bars and gap_bars <= 6 and (time.time() - float(self._last_fallback_poll_ts or 0.0)) >= 20.0:
                        self._last_fallback_poll_ts = time.time()
                        fill_end = ts_ms - 1
                        kl = await self.client.get_klines(self.symbol, interval="3m", limit=min(10, gap_bars + 2), startTime=expected, endTime=fill_end)
                        for kk in kl:
                            kk = dict(kk)
                            kk["is_closed"] = True
                            kk["feed_source"] = "rest_backfill"
                            if int(kk.get("timestamp", 0) or 0) < ts_ms:
                                await self._on_kline_impl(self.symbol, kk)
                except Exception as e:
                    self._logger.warning("[%s] WS gap backfill failed: %s", self.symbol, e)

        bar = self._kline_to_bar(kline)
        try:
            self._last_closed_kline_start_ms = ts_ms or int(kline.get("timestamp", kline.get("t", 0)) or 0)
        except Exception as _e:
            EXCEPTION_LOG.record("main.on_kline_last_closed_ms", _e)
        # Calculate price change from previous close to current close
        if self.state.prev_price > 0:
            self.state.price_change_percent = ((bar.close - self.state.prev_price) / self.state.prev_price) * 100
            self._logger.debug("[%s] Closed bar price updated: %.2f -> %.2f (change: %.2f%%)", self.symbol, self.state.prev_price, bar.close, self.state.price_change_percent)
        else:
            self._logger.debug("[%s] Initial closed bar price set: %.2f", self.symbol, bar.close)
        # Update previous price for next calculation
        self.state.prev_price = bar.close
        self.state.last_price = bar.close
        if bool(getattr(self, "_historical_loaded", False)):
            self._live_closed_bars = int(getattr(self, "_live_closed_bars", 0) or 0) + 1
            try:
                setattr(self.trader, "_live_closed_bars", int(self._live_closed_bars))
            except Exception:
                pass
        self._maybe_reload_trader_from_state()
        prev_pending_bar = getattr(self.trader, "_pending_signal_bar", -1)
        prev_pending_side = getattr(self.trader, "_pending_signal_side", None)
        prev_pending_stage = str(getattr(self.trader, "_pending_stage", "") or "")
        self._record_live_feed_bar(kline, bar)
        try:
            from engine.orthogonal.runtime import get_runtime

            qv = float(kline.get("quote_volume", kline.get("q", 0)) or 0.0)
            raw_tb = kline.get("taker_buy_quote_volume", kline.get("Q"))
            taker = -1.0
            if raw_tb is not None and str(raw_tb).strip() != "":
                try:
                    taker = float(raw_tb)
                except (TypeError, ValueError):
                    taker = -1.0
            close_ms = int(self._ws_last_closed_close_time_ms or 0)
            if close_ms <= 0 and ts_ms:
                close_ms = int(ts_ms) + int(self._kline_interval_ms)
            get_runtime().book_ticks.push_bar(
                self.symbol,
                ts_ms=int(close_ms or ts_ms or 0),
                quote=qv,
                taker_buy_quote=taker,
            )
        except Exception as _e:
            EXCEPTION_LOG.record("main.on_kline_push_bar_quote", _e)
        try:
            from engine.position_continuity.portfolio_mode_clock import maybe_advance_on_agent_closed_bar

            maybe_advance_on_agent_closed_bar(self, kline=kline, state_writer=self.state_writer)
        except Exception as _e:
            EXCEPTION_LOG.record("main.portfolio_mode_clock", _e)
        catch_up: list[Any] = []
        if getattr(self, "_exit_duty_held", False) and getattr(self.trader, "_position", None) is not None:
            missed = getattr(self, "_exit_duty_bar", None)
            if missed is not None:
                try:
                    catch_up = list(self.trader._manage_position(missed) or [])
                    self._exit_duty_held = False
                    self._exit_duty_bar = None
                except Exception as _ce:
                    EXCEPTION_LOG.record("main.exit_duty_catch_up", _ce)
        try:
            events = self.trader.on_bar(bar)
            self._exit_duty_held = False
            self._exit_duty_bar = None
        except Exception as _e:
            EXCEPTION_LOG.record("main.on_bar", _e)
            self._logger.error("[%s] trader.on_bar failed: %s", self.symbol, _e)
            events = []
            try:
                await self._recover_after_on_bar_exception(bar)
            except Exception as _re:
                EXCEPTION_LOG.record("main.on_bar_recover", _re)
        if catch_up:
            events = list(catch_up) + list(events or [])
        # P0-3 数据STALE冻结：回补/迟到 bar 不产生新开仓信号（signal_id 源头冻结）。
        # bar_ts 未推进的去重已由上方 ts_ms 检查处理；这里冻结的是
        # 「用旧数据计算出的开仓意图」：CLOSE/REDUCE/TRAIL 保留（降风险不受冻结影响）。
        try:
            _stale_freeze_on = str(
                os.environ.get("V5_OPEN_STALE_FREEZE_ENABLE", "1") or "1"
            ).strip().lower() not in {"0", "false", "no", "off"}
        except Exception:
            _stale_freeze_on = True
        _bar_is_backfill = str(kline.get("feed_source", "") or "").strip().lower() == "rest_backfill"
        _bar_close_ms = int(self._ws_last_closed_close_time_ms or 0)
        _bar_delay_ms = int(time.time() * 1000) - _bar_close_ms if _bar_close_ms > 0 else 0
        try:
            _max_delay_ms = int(
                float(
                    os.environ.get(
                        "V5_OPEN_BAR_MAX_DELAY_MS",
                        str(int(self._kline_interval_ms) * 3 + 90_000),
                    )
                    or 0
                )
            )
        except Exception:
            _max_delay_ms = int(self._kline_interval_ms) * 3 + 90_000
        self._market_data_stale = bool(
            _stale_freeze_on
            and (_bar_is_backfill or (_bar_close_ms > 0 and _bar_delay_ms > _max_delay_ms))
        )
        if self._market_data_stale:
            _had_pending = int(getattr(self.trader, "_pending_signal_bar", -1)) >= 0
            _n_open_frozen = 0
            _kept_events = []
            for _e0 in events:
                if getattr(_e0, "event", None) in (EventType.OPEN_LONG, EventType.OPEN_SHORT):
                    _n_open_frozen += 1
                    continue
                _kept_events.append(_e0)
            events = _kept_events
            trend_open_evt = None
            if _n_open_frozen:
                try:
                    # trader.on_bar creates an unconfirmed local position before
                    # returning OPEN_*. Dropping the stale event must roll that
                    # reservation back or the dashboard shows a zero-qty ghost.
                    self.trader.abort_open()
                    if getattr(self.trader, "_position", None) is None:
                        self.state.position_open = False
                        self.state.entry_price = 0.0
                        self.state.unrealized_pnl = 0.0
                except Exception as _e:
                    EXCEPTION_LOG.record("main.stale_freeze_abort_open", _e)
            if _had_pending or _n_open_frozen:
                try:
                    self.trader._pending_signal_bar = -1
                    self.trader._pending_signal_side = None
                    self.trader._pending_stage = ""
                except Exception as _e:
                    EXCEPTION_LOG.record("main.stale_freeze_clear_pending", _e)
                self._logger.warning(
                    "[%s] SIGNAL_FROZEN_STALE: bar backfill=%s delay=%.1fs (max %.1fs) — pending/open dropped (%d)",
                    self.symbol,
                    _bar_is_backfill,
                    _bar_delay_ms / 1000.0,
                    _max_delay_ms / 1000.0,
                    _n_open_frozen,
                )
                try:
                    self._record_execution_event(
                        stage="signal",
                        event="SIGNAL_FROZEN_STALE",
                        reason=(
                            f"backfill={int(_bar_is_backfill)} delay_ms={_bar_delay_ms} "
                            f"max_delay_ms={_max_delay_ms} opens_frozen={_n_open_frozen}"
                        )[:400],
                        payload={
                            "bar_close_ms": _bar_close_ms,
                            "delay_ms": _bar_delay_ms,
                            "backfill": _bar_is_backfill,
                            "opens_frozen": _n_open_frozen,
                            "had_pending": _had_pending,
                        },
                    )
                except Exception as _e:
                    EXCEPTION_LOG.record("main.stale_freeze_event", _e)
        # SPES v6: Adaptive Strategy Router shadow + trend continuation (P3).
        trend_open_evt = None
        try:
            from engine.regime_router import maybe_shadow_from_trader
            state_dir = Path(getattr(self.state_writer, "_dir", DASHBOARD_STATE_DIR))
            decision = getattr(self.trader, "_router_decision", None)
            if decision is None:
                decision = maybe_shadow_from_trader(
                    state_dir=state_dir,
                    trader=self.trader,
                    symbol=str(self.symbol or ""),
                    price=float(bar.close or 0.0),
                    btc_bias=str(BTCDirectionManager.get_trend_bias() or "FLAT"),
                    bar_ts_ms=int(self._last_closed_kline_start_ms or 0),
                )
            else:
                maybe_shadow_from_trader(
                    state_dir=state_dir,
                    trader=self.trader,
                    symbol=str(self.symbol or ""),
                    price=float(bar.close or 0.0),
                    btc_bias=str(BTCDirectionManager.get_trend_bias() or "FLAT"),
                    bar_ts_ms=int(self._last_closed_kline_start_ms or 0),
                )
            # Do not advance/fire trend FSM during history warmup (burns episodes + cooldown).
            if bool(getattr(self, "_historical_loaded", False)):
                trend_open_evt = self._advance_trend_continuation(
                    decision=decision,
                    bar=bar,
                    state_dir=state_dir,
                )
        except Exception as _e:
            EXCEPTION_LOG.record("main.regime_router_shadow", _e)
        try:
            from engine.orthogonal.runtime import maybe_record_orthogonal_shadow
            _ortho_perm = maybe_record_orthogonal_shadow(
                state_dir=Path(getattr(self.state_writer, "_dir", DASHBOARD_STATE_DIR)),
                trader=self.trader,
                symbol=str(self.symbol or ""),
                price=float(bar.close or 0.0),
                bar=bar,
                bar_ts_ms=int(self._last_closed_kline_start_ms or 0),
                old_decision=getattr(self.trader, "_router_decision", None),
            )
            self._last_orthogonal_perm = _ortho_perm
            try:
                from engine.orthogonal.constants import enforce_enabled as _ortho_enf
                from engine.orthogonal.live_gate import existing_position_action
                if _ortho_enf() and _ortho_perm is not None:
                    pos = getattr(self.trader, "_position", None)
                    pos_side = ""
                    confirmed = False
                    if pos is not None:
                        raw_side = str(getattr(getattr(pos, "side", None), "value", getattr(pos, "side", "")) or "")
                        pos_side = raw_side.upper()
                        if pos_side in {"BUY"}:
                            pos_side = "LONG"
                        elif pos_side in {"SELL"}:
                            pos_side = "SHORT"
                        confirmed = bool(getattr(pos, "confirmed", False))
                    act = existing_position_action(
                        _ortho_perm,
                        has_position=bool(
                            confirmed
                            and (self.state.position_open or self.trader.has_position)
                        ),
                        side=pos_side,
                    )
                    if act and act.get("flatten") and (not self._ortho_unknown_only(_ortho_perm)):
                        self._ortho_pending_exit = act
                    elif act and act.get("directive") == "REDUCE":
                        self._ortho_pending_exit = act
                    else:
                        self._ortho_pending_exit = None
                    if act and act.get("directive") == "PROTECT":
                        # Cancel-intent for unfilled opens only; never flatten on PROTECT/UNKNOWN.
                        try:
                            from engine.orthogonal.runtime import get_runtime
                            sh = get_runtime().shock
                            if sh.mark_cancel_applied(sh.state.event_id):
                                self.trader.abort_open()
                        except Exception:
                            pass
            except Exception as _oe:
                EXCEPTION_LOG.record("main.orthogonal_enforce_existing", _oe)
        except Exception as _e:
            EXCEPTION_LOG.record("main.orthogonal_shadow", _e)
        try:
            self._ws_recent_closed.append({
                "ts_ms": int(self._last_closed_kline_start_ms or 0),
                "close_time_ms": int(self._ws_last_closed_close_time_ms or 0),
                "o": float(bar.open),
                "h": float(bar.high),
                "l": float(bar.low),
                "c": float(bar.close),
                "v": float(bar.volume),
            })
        except Exception as _e:
            EXCEPTION_LOG.record("main.on_kline_process", _e)
        self.state.last_events = [evt.to_dict() for evt in events]
        # Tentative — OPEN_* creates unconfirmed local position before fill;
        # re-sync again after event handlers (abort_open may clear ghosts).
        self.state.position_open = self.trader.has_position

        # P3: trend continuation entry (only when TREND_OPENS=1 and no local position).
        if (
            trend_open_evt is not None
            and bool(getattr(self, "_historical_loaded", False))
            and (not self.state.position_open)
            and (not self.trader.has_position)
        ):
            try:
                from engine.regime_router import trend_opens_enabled as _tops
                if _tops():
                    events = list(events) + [trend_open_evt]
                    self.state.last_events = [evt.to_dict() for evt in events]
                else:
                    self._logger.info("[%s] Trend continuation held (TREND_OPENS=0)", self.symbol)
            except Exception as _e:
                EXCEPTION_LOG.record("main.trend_cont_open_evt", _e)
        elif trend_open_evt is not None and (
            self.state.position_open or self.trader.has_position
            or getattr(self.trader, "mr_entry_reserved", lambda: False)()
        ):
            self._logger.info("[%s] Trend continuation skipped: already in position or MR pending", self.symbol)
        try:
            exit_evt = self._maybe_ortho_directive_close(bar)
            if exit_evt is not None:
                events = list(events) + [exit_evt]
                self.state.last_events = [evt.to_dict() for evt in events]
        except Exception as _e:
            EXCEPTION_LOG.record("main.orthogonal_directive_close", _e)
        if self.state_writer:
            from dashboard.state import SignalRecord
            omega = getattr(self.trader, "_cur_omega", 0.0)
            bar_idx = getattr(self.trader, "_bar_idx", 0)
            pending_signal_bar = getattr(self.trader, "_pending_signal_bar", -1)
            pending_signal_side = getattr(self.trader, "_pending_signal_side", None)
            if pending_signal_side and pending_signal_bar == bar_idx:
                signal = SignalRecord(
                    timestamp=time.time(),
                    symbol=self.symbol,
                    signal_type="V5",
                    side=str(getattr(pending_signal_side, "value", pending_signal_side)),
                    omega=omega,
                    entry_price=bar.close,
                    action="pending",
                    reject_reason=f"Waiting for {int(self.trader.effective_confirm_bars())} confirm bars",
                    signal_tier=getattr(self.trader, "signal_tier", ""),
                )
                self.state_writer.record_signal(signal)
                self.state_writer.flush()

            pending_stage = str(getattr(self.trader, "_pending_stage", "") or "")
            if pending_stage == "CONFIRMED" and prev_pending_stage != "CONFIRMED":
                signal = SignalRecord(
                    timestamp=time.time(),
                    symbol=self.symbol,
                    signal_type="V5",
                    side=str(getattr(pending_signal_side, "value", pending_signal_side) or ""),
                    omega=omega,
                    entry_price=bar.close,
                    action="confirmed",
                    reject_reason="",
                    signal_tier=getattr(self.trader, "signal_tier", ""),
                )
                self.state_writer.record_signal(signal)
                self.state_writer.flush()
                try:
                    self._record_execution_event(
                        stage="signal",
                        event="CONFIRMED",
                        reason=str(getattr(self.trader, "_pending_signal_id", "") or "confirm_bars_elapsed"),
                        side=str(getattr(pending_signal_side, "value", pending_signal_side) or ""),
                    )
                except Exception:
                    pass

            has_open = any(
                getattr(evt, "event", None) in (EventType.OPEN_LONG, EventType.OPEN_SHORT)
                for evt in events
            )
            if prev_pending_bar >= 0 and pending_signal_bar < 0 and (not has_open):
                reason = str(getattr(self.trader, "_last_open_block_reason", "") or "ConfirmOpenFailed")
                signal = SignalRecord(
                    timestamp=time.time(),
                    symbol=self.symbol,
                    signal_type="V5",
                    side=str(getattr(prev_pending_side, "value", prev_pending_side) or ""),
                    omega=omega,
                    entry_price=bar.close,
                    action="rejected",
                    reject_reason=reason,
                    signal_tier=getattr(self.trader, "signal_tier", ""),
                )
                self.state_writer.record_signal(signal)
                self.state_writer.flush()

            filter_reason = str(getattr(self.trader, "_last_open_block_reason", "") or "")
            if (
                filter_reason
                and (not has_open)
                and pending_signal_bar < 0
                and (not self.trader.has_position)
                and (not filter_reason.startswith("Cooldown_Period_Active"))
                and filter_reason not in {"AlreadyHasPosition", "NoSide"}
            ):
                now_ts = time.time()
                if (
                    filter_reason != self._last_filter_reject_reason
                    or (now_ts - float(self._last_filter_reject_ts or 0.0)) >= 900.0
                ):
                    self._last_filter_reject_reason = filter_reason
                    self._last_filter_reject_ts = now_ts
                    signal = SignalRecord(
                        timestamp=now_ts,
                        symbol=self.symbol,
                        signal_type="V5",
                        side="",
                        omega=omega,
                        entry_price=bar.close,
                        action="filtered",
                        reject_reason=filter_reason,
                        signal_tier=getattr(self.trader, "signal_tier", ""),
                    )
                    self.state_writer.record_signal(signal)
                    self.state_writer.flush()

        # Process events
        try:
            for evt in events:
                await self._process_event(evt)
        except asyncio.CancelledError:
            if bool(getattr(self, "_open_intent_persisted", False)):
                try:
                    self._record_execution_event(
                        stage="order",
                        event="CANCELLED_ON_KLINE_AFTER_INTENT",
                        reason="wait_for_on_kline",
                        side=str(getattr(self, "_last_open_side", "") or ""),
                        client_order_id=str(getattr(self, "_last_open_client_order_id", "") or ""),
                    )
                except Exception:
                    pass
            raise
        # After OPEN reject/abort, drop ghost so heartbeat won't desync-flatten
        self.state.position_open = bool(self.trader.has_position)
        if not self.state.position_open:
            self.state.entry_price = 0.0
            self.state.unrealized_pnl = 0.0

    async def _process_event(self, evt: TradeEvent) -> None:
        """Process a single V5 trade event."""
        self._logger.info(
            "[%s] V5 Event: %s",
            self.symbol,
            json.dumps(evt.to_dict(), indent=2, default=str),
        )

        if evt.event in (EventType.OPEN_LONG, EventType.OPEN_SHORT):
            await self._handle_open(evt)
        elif evt.event == EventType.CLOSE_MAX_RR:
            await self._handle_harvest_reduce(evt)
        elif evt.event in (
            EventType.CLOSE_STOP,
            EventType.CLOSE_GHOST_GUARD,
            EventType.CLOSE_TRAIL,
            EventType.CLOSE_TIMEOUT,
            EventType.CLOSE_DRAWDOWN_TP,
            EventType.CLOSE_BTC_REVERSAL,
            EventType.CLOSE_BTC_DIR_REVERSAL,
            EventType.CLOSE_TURN_FOLLOW,
            EventType.CLOSE_LOGIC_KILL,
            EventType.CLOSE_TREND_INVALIDATE,
            EventType.CLOSE_HERMES_STOPLOSS,
            EventType.CLOSE_HERMES_TAKEPROFIT,
            EventType.CLOSE_TIME_DECAY,
        ):
            await self._handle_close(evt)
        elif evt.event in (
            EventType.REDUCE_BTC_REVERSAL,
            EventType.REDUCE_BTC_DIR_REVERSAL,
            EventType.REDUCE_PRINCIPAL_OUT,
        ):
            await self._handle_reduce(evt)
        elif evt.event == EventType.TRAIL_UPDATE:
            self._logger.info(
                "[%s] Trailing stop updated: new_stop=%.8f best_r=%.2f",
                self.symbol,
                evt.new_trail_stop,
                evt.best_r,
            )
            try:
                evt_side = _evt_side_value(evt)
                src = str(getattr(evt, "instruction_source", "") or "").strip()
                audit_id = str(getattr(evt, "audit_id", "") or "").strip()
                reason = f"src={src or 'strategy'}|new_stop={float(getattr(evt,'new_trail_stop',0.0) or 0.0):.8f}|best_r={float(getattr(evt,'best_r',0.0) or 0.0):.2f}"
                if audit_id:
                    reason = f"{reason}|audit_id={audit_id}"
                self._record_execution_event(
                    stage="trail",
                    event="TRAIL_UPDATE",
                    reason=reason,
                    side=str(evt_side or ""),
                )
            except Exception as _e:
                EXCEPTION_LOG.record("main.process_event_hermes_tp", _e)
            # Update trailing stop on exchange
            if not self.dry_run and self.state.position_open:
                try:
                    audit_id = str(getattr(evt, "audit_id", "") or "").strip()
                    src0 = str(getattr(evt, "instruction_source", "") or "").strip().lower()
                    is_hermes = src0 in {"hermes_stoploss", "hermes_takeprofit"}
                    evt_side = _evt_side_value(evt)
                    sl_side = "SELL" if evt_side == "LONG" else "BUY"
                    position_side = self._exchange_position_side(str(evt_side or ""))
                    if not position_side:
                        self._logger.warning("[%s] POSITION_MODE_UNKNOWN: keep existing trail SL", self.symbol)
                        pos = None
                        kept_stops = None
                    else:
                        # Place the replacement first. Cancelling the live stop
                        # before the new one is accepted leaves the position naked
                        # when the exchange rejects the new price.
                        kept_stops = None
                        try:
                            kept_stops = list(await self._get_protective_orders())
                        except Exception as _book_e:
                            self._logger.warning(
                                "[%s] trail replace: stop book unknown, existing stops will be kept: %s",
                                self.symbol,
                                _book_e,
                            )
                        pos = await self.client.get_position(self.symbol)
                        from engine.live.exec_safety import stop_would_loosen

                        tighter = stop_would_loosen(str(evt_side or ""), float(evt.new_trail_stop), kept_stops)
                        if tighter > 0:
                            self._logger.warning(
                                "[%s] TRAIL_REFUSED_LOOSER: new_stop=%.8f would loosen resting stop %.8f; kept",
                                self.symbol,
                                float(evt.new_trail_stop),
                                tighter,
                            )
                            self._record_execution_event(
                                stage="trail",
                                event="TRAIL_REFUSED_LOOSER",
                                reason=f"src={src0 or 'strategy'}|new_stop={float(evt.new_trail_stop):.8f}|resting={tighter:.8f}|audit_id={audit_id}",
                                side=str(evt_side or ""),
                            )
                            pos = None
                    if pos:
                        amt = float(pos.get("positionAmt", 0) or 0)
                        sl_qty = abs(amt)
                        if sl_qty > 0:
                            # Place main trailing stop
                            sl_coid = ""
                            try:
                                sl_coid = self._make_client_order_id("S")
                            except Exception:
                                sl_coid = ""
                            sl_order = await self.client.place_stop_market_order(
                                symbol=self.symbol,
                                side=sl_side,
                                quantity=sl_qty,
                                stop_price=float(evt.new_trail_stop),
                                position_side=position_side,
                                client_order_id=sl_coid,
                            )
                            sl_order = await self._reconcile_stop_result(
                                sl_order,
                                sl_side=sl_side,
                                position_side=position_side,
                                stop_price=float(evt.new_trail_stop),
                                client_order_id=sl_coid,
                                context="TRAIL_UPDATE",
                            )
                            if sl_order.error:
                                self._logger.error(
                                    "[%s] Failed to update trailing stop: %s; existing stop kept",
                                    self.symbol,
                                    sl_order.error,
                                )
                                if not kept_stops:
                                    try:
                                        await self._ensure_protective_stop(
                                            position_side=str(evt_side or ""),
                                            exchange_qty=float(sl_qty or 0.0),
                                            stop_loss=float(evt.new_trail_stop),
                                            protective_orders=None,
                                            force=True,
                                        )
                                    except Exception as _e:
                                        EXCEPTION_LOG.record("main.process_event_hermes_tp_audit", _e)
                                if audit_id and is_hermes:
                                    self._record_execution_event(
                                        stage="hermes",
                                        event="STOP_ACK_FAILED" if src0 == "hermes_stoploss" else "TP_STOP_ACK_FAILED",
                                        reason=f"audit_id={audit_id}|err={sl_order.error}",
                                        side=str(evt_side or ""),
                                        client_order_id=str(sl_coid or ""),
                                        order_id=int(getattr(sl_order, "order_id", 0) or 0),
                                    )
                                    try:
                                        if src0 == "hermes_stoploss":
                                            self.trader.mark_hermes_stop_apply_failed(audit_id)
                                        elif src0 == "hermes_takeprofit":
                                            self.trader.mark_hermes_tp_apply_failed(audit_id)
                                    except Exception as _e:
                                        EXCEPTION_LOG.record("main.process_event_hermes_tp_apply_failed", _e)
                            else:
                                self._logger.info(
                                    "[%s] Trailing stop updated on exchange: id=%s stop=%.8f",
                                    self.symbol,
                                    sl_order.order_id,
                                    float(evt.new_trail_stop),
                                )
                                if audit_id and is_hermes:
                                    self._record_execution_event(
                                        stage="hermes",
                                        event="STOP_ACK_SUCCESS" if src0 == "hermes_stoploss" else "TP_STOP_ACK_SUCCESS",
                                        reason=f"audit_id={audit_id}|score={float(getattr(evt,'audit_score',0.0) or 0.0):.1f}|step={float(getattr(evt,'audit_step_pct',0.0) or 0.0):.0f}|decision={str(getattr(evt,'audit_decision','') or '')}",
                                        side=str(evt_side or ""),
                                        client_order_id=str(sl_coid or ""),
                                        order_id=int(getattr(sl_order, "order_id", 0) or 0),
                                    )
                                    try:
                                        if src0 == "hermes_stoploss":
                                            self.trader.confirm_hermes_stop_applied(audit_id)
                                        elif src0 == "hermes_takeprofit":
                                            self.trader.confirm_hermes_tp_applied(audit_id)
                                    except Exception as _e:
                                        EXCEPTION_LOG.record("main.process_event_hermes_tp_applied", _e)
                                if kept_stops:
                                    from engine.live.exec_safety import stops_to_retire_after_ack

                                    for old in stops_to_retire_after_ack(
                                        kept_stops,
                                        new_order_id=int(getattr(sl_order, "order_id", 0) or 0),
                                        new_client_id=str(sl_coid or ""),
                                        keep_take_profit=True,
                                    ):
                                        await self._cancel_one_protective(old, context="TRAIL_UPDATE_RETIRE")
                                elif kept_stops is None:
                                    self._logger.warning(
                                        "[%s] trail ack left previous stops in place: book was unknown",
                                        self.symbol,
                                    )
                    await self._cleanup_residual_protective_orders(context="TRAIL_UPDATE", expect_position_open=True)
                except Exception as e:
                    self._logger.error("[%s] Failed to update trailing stop: %s", self.symbol, e)

    async def _reconcile_close_order_result(
        self,
        result: Any,
        *,
        close_coid: str,
        position_side_label: str,
    ) -> Any:
        """``close_position`` 返回 error 时：按 clientOrderId / 空仓回读尝试对齐交易所真相。"""
        if result is None or not getattr(result, "error", None):
            return result
        if not should_attempt_close_reconcile(str(result.error)):
            return result
        err0 = str(result.error or "")
        try:
            rec = await reconcile_market_close_order(
                self.client,
                self.symbol,
                client_order_id=close_coid,
                logger=self._logger,
            )
        except Exception as _re:
            self._logger.warning("[%s] Close reconcile raised: %s", self.symbol, _re)
            rec = None
        if rec is not None and not getattr(rec, "error", None):
            try:
                self._record_execution_event(
                    stage="close",
                    event="RECONCILED_CLOSE_AFTER_CLIENT_ERROR",
                    reason=err0[:240],
                    side=str(position_side_label or ""),
                    client_order_id=close_coid,
                    order_id=int(getattr(rec, "order_id", 0) or 0),
                    position_lifecycle_id=str(getattr(self, "_last_open_client_order_id", "") or "").strip(),
                )
            except Exception as _e:
                EXCEPTION_LOG.record("_reconcile_close_order_result.record_execution_event", _e)
            return rec
        return result

    async def _reconcile_reduce_order_result(
        self,
        result: Any,
        *,
        reduce_coid: str,
        pre_qty_abs: float,
        reduce_ratio: float,
        context_tag: str,
    ) -> Any:
        """``reduce_position`` / 减仓市价返回 error 时的对账（clientOrderId 或仓位数量）。"""
        if result is None or not getattr(result, "error", None):
            return result
        if not should_attempt_reduce_reconcile(str(result.error)):
            return result
        err0 = str(result.error or "")
        try:
            rec = await reconcile_reduce_market_order(
                self.client,
                self.symbol,
                client_order_id=reduce_coid,
                pre_qty_abs=float(pre_qty_abs) if float(pre_qty_abs or 0.0) > 1e-12 else None,
                reduce_ratio=float(reduce_ratio or 0.0),
                logger=self._logger,
            )
        except Exception as _re:
            self._logger.warning("[%s] Reduce reconcile raised: %s", self.symbol, _re)
            rec = None
        if rec is not None and not getattr(rec, "error", None):
            try:
                self._record_execution_event(
                    stage="order",
                    event="RECONCILED_REDUCE_AFTER_CLIENT_ERROR",
                    reason=f"{context_tag}|{err0[:200]}",
                    side=str(getattr(self.state, "position_side", "") or "NONE"),
                    client_order_id=reduce_coid,
                    order_id=int(getattr(rec, "order_id", 0) or 0),
                    position_lifecycle_id=str(getattr(self, "_last_open_client_order_id", "") or "").strip(),
                )
            except Exception as _e:
                EXCEPTION_LOG.record("_reconcile_reduce_order_result.record_execution_event", _e)
            return rec
        return result

    async def _reconcile_stop_result(
        self,
        sl_order: Any,
        *,
        sl_side: str,
        position_side: str,
        stop_price: float,
        client_order_id: str,
        context: str,
    ) -> Any:
        """``place_stop_market_order`` 返回 error 后：再扫盘确认保护单是否已存在。"""
        if sl_order is None or not getattr(sl_order, "error", None):
            return sl_order
        if not should_attempt_stop_reconcile(str(sl_order.error)):
            return sl_order
        err0 = str(sl_order.error or "")
        try:
            fixed = await reconcile_stop_market_after_place_error(
                self.client,
                self.symbol,
                side=str(sl_side or ""),
                position_side=str(position_side or ""),
                stop_price=float(stop_price or 0.0),
                client_order_id=str(client_order_id or ""),
                logger=self._logger,
            )
        except Exception as _re:
            self._logger.warning("[%s] Stop reconcile raised: %s", self.symbol, _re)
            fixed = None
        if fixed is not None and not getattr(fixed, "error", None):
            try:
                self._record_execution_event(
                    stage="order",
                    event="RECONCILED_STOP_AFTER_CLIENT_ERROR",
                    reason=f"{context}|{err0[:200]}",
                    side=str(getattr(self.state, "position_side", "") or ""),
                    client_order_id=str(client_order_id or ""),
                    order_id=int(getattr(fixed, "order_id", 0) or 0),
                    position_lifecycle_id=str(getattr(self, "_last_open_client_order_id", "") or "").strip(),
                )
            except Exception as _e:
                EXCEPTION_LOG.record("_reconcile_stop_result.record_execution_event", _e)
            return fixed
        return sl_order

    def _bind_router_hook(self) -> None:
        """Classify after indicators, before MR/TREND opens (trader.on_bar hook)."""
        def _hook():
            try:
                from engine.regime_router import decision_from_trader
                from engine.alpha_override import BTCDirectionManager
                return decision_from_trader(
                    self.trader,
                    symbol=str(self.symbol or ""),
                    price=float(getattr(self.trader, "_cur_price", 0.0) or 0.0),
                    btc_bias=str(BTCDirectionManager.get_trend_bias() or "FLAT"),
                )
            except Exception:
                return None
        try:
            self.trader._router_classify_hook = _hook
        except Exception:
            pass

    def _router_tag(self, reason: str, *, engine_source: str = "ROUTER") -> str:
        d = getattr(self.trader, "_router_decision", None)
        reg = str(getattr(d, "regime", "") or "")
        return f"{reason}|engine={engine_source}|regime={reg or 'NA'}"

    def _advance_trend_continuation(self, *, decision: Any, bar: Bar, state_dir: Path) -> TradeEvent | None:
        """P3: push Breakout→Pullback→Continuation; shadow stages; optionally return OPEN evt."""
        import json
        from engine.regime_router import shadow_enabled, trend_opens_enabled
        from engine.trader import EventType, Side, TradeEvent

        ortho_ok_probe = False
        ortho_perm = None
        try:
            from engine.orthogonal.constants import enforce_enabled as _oenf
            from engine.orthogonal.runtime import last_permission
            from engine.orthogonal.live_gate import evaluate_new_open
            if _oenf():
                ortho_perm = last_permission(str(self.symbol or "")) or getattr(self, "_last_orthogonal_perm", None)
                if ortho_perm is not None and str(ortho_perm.entry_mode or "") == "FAST_PROBE":
                    want = str(ortho_perm.allowed_direction or "")
                    ok_p, _ = evaluate_new_open(ortho_perm, engine="TREND", side=want)
                    ortho_ok_probe = bool(ok_p)
        except Exception:
            ortho_ok_probe = False
        portfolio_trend_ok = False
        portfolio_decision = None
        try:
            from engine.orthogonal.constants import (
                ENGINE_TREND,
                portfolio_enforce_enabled,
                portfolio_regime_active,
            )
            from engine.orthogonal.runtime import last_portfolio_decision
            if portfolio_regime_active():
                portfolio_decision = last_portfolio_decision()
                portfolio_trend_ok = (
                    portfolio_decision is not None
                    and str(getattr(portfolio_decision, "portfolio_engine", "") or "") == ENGINE_TREND
                )
        except Exception:
            portfolio_trend_ok = False
        search_permit = None
        try:
            from engine.orthogonal.fast_trend_search import compute_fast_trend_search_permit

            search_permit = compute_fast_trend_search_permit(portfolio_decision)
        except Exception:
            search_permit = None
        if portfolio_enforce_enabled():
            if not portfolio_trend_ok and not ortho_ok_probe:
                if search_permit is not None and search_permit.grants_trend_search:
                    try:
                        from engine.live.fast_trend_search_shadow import run_fast_trend_search_shadow_tick

                        run_fast_trend_search_shadow_tick(
                            self,
                            permit=search_permit,
                            decision=decision,
                            bar=bar,
                            state_dir=state_dir,
                            trend_engine=self._trend_cont_search_shadow,
                            last_stage_key=self._fast_search_stage_keys,
                        )
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.fast_trend_search_shadow", _e)
                    return None
                try:
                    self._trend_cont.reset(reason="portfolio_not_trend")
                    self._trend_cont_search_shadow.reset(reason="portfolio_not_trend")
                except Exception:
                    pass
                return None
        elif decision is None or not getattr(decision, "trend_allowed", False):
            if not ortho_ok_probe:
                try:
                    self._trend_cont.reset(reason="mr_or_transition_world")
                except Exception:
                    pass
                return None
        # MIXED probe is a sized open, not a new continuation episode.
        # Do not wait for live bars or invert onto TRANSITION-only coins.
        if ortho_ok_probe:
            probe = self._build_fast_probe_event(bar)
            if probe is not None:
                return probe
        try:
            seeded_stage = str(getattr(self._trend_cont.state, "stage", "") or "")
        except Exception:
            seeded_stage = ""
        if int(getattr(self, "_live_closed_bars", 0) or 0) < self._trend_min_live_bars_after_init():
            if seeded_stage not in {"BREAKOUT", "PULLBACK"}:
                return None
        if self.state.position_open or self.trader.has_position:
            return None
        if getattr(self.trader, "mr_entry_reserved", lambda: False)():
            return None

        atr = float(getattr(self.trader, "_cur_atr", 0.0) or 0.0)
        if atr != atr or atr <= 0:
            return None
        ema50 = float(getattr(self.trader, "_ema_50", 0.0) or 0.0)
        ema200 = float(getattr(self.trader, "_ema_200", 0.0) or 0.0)
        vol_ratio = float(getattr(self.trader, "_cur_vol_ratio", 1.0) or 1.0)
        if vol_ratio != vol_ratio:
            vol_ratio = 1.0
        bar_idx = int(getattr(self.trader, "_bar_idx", 0) or 0)
        snap = None
        try:
            snap = getattr(self.trader, "_htf", None)
            snap = snap.snapshot() if snap is not None else None
        except Exception:
            snap = None
        try:
            from engine.live.btc_observer import current_bias
            bb = str(current_bias() or BTCDirectionManager.get_trend_bias() or "FLAT")
        except Exception:
            bb = str(BTCDirectionManager.get_trend_bias() or "FLAT")
        router_regime = str(getattr(decision, "regime", "") or "")
        effective_regime = router_regime
        try:
            from engine.trend_continuation_engine import resolve_effective_trend_context
            effective_regime, bb = resolve_effective_trend_context(
                router_regime=router_regime,
                btc_bias=bb,
                portfolio_engine=str(getattr(portfolio_decision, "portfolio_engine", "") or ""),
                portfolio_direction=str(getattr(portfolio_decision, "portfolio_direction", "") or ""),
                permission_engine=str(getattr(ortho_perm, "allowed_engine", "") or ""),
                permission_direction=str(getattr(ortho_perm, "allowed_direction", "") or ""),
                permission_gate=str(getattr(ortho_perm, "current_entry_gate", "") or ""),
            )
        except Exception:
            effective_regime = router_regime
        st, sig = self._trend_cont.on_bar(
            regime=effective_regime,
            bar_idx=bar_idx,
            open_=float(bar.open),
            high=float(bar.high),
            low=float(bar.low),
            close=float(bar.close),
            ema50=ema50,
            ema200=ema200,
            atr=atr,
            vol_ratio=vol_ratio,
            htf_ema20=float(getattr(snap, "ema20_4h", 0.0) or 0.0) if snap is not None else 0.0,
            htf_ema50=float(getattr(snap, "ema50_4h", 0.0) or 0.0) if snap is not None else 0.0,
            htf_atr=float(getattr(snap, "atr_4h", 0.0) or 0.0) if snap is not None else 0.0,
            btc_bias=bb,
            symbol=str(self.symbol or ""),
        )
        stage_key = f"{st.stage}|{st.side}|{st.last_reason}"
        if shadow_enabled() and stage_key != self._last_trend_stage_key:
            self._last_trend_stage_key = stage_key
            try:
                path = Path(state_dir) / "trend_continuation_shadow.jsonl"
                row = {
                    "ts": time.time(),
                    "symbol": self.symbol,
                    "regime": effective_regime,
                    "router_regime": router_regime,
                    "score": getattr(decision, "score", 0.0),
                    "stage": st.stage,
                    "side": st.side,
                    "reason": st.last_reason,
                    "breakout_price": st.breakout_price,
                    "pullback_extreme": st.pullback_extreme,
                    "episode_id": st.episode_id,
                    "price": float(bar.close),
                    "bar_ts_ms": int(self._last_closed_kline_start_ms or 0),
                    "signal": sig.to_dict() if sig is not None else None,
                    "opens_enabled": bool(trend_opens_enabled()),
                }
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
            except Exception as _e:
                EXCEPTION_LOG.record("trend_cont.shadow", _e)

        if sig is None:
            return None
        self._logger.info(
            "[%s] Trend continuation signal %s px=%.6f sl=%.6f %s",
            self.symbol, sig.side, sig.entry_price, sig.stop_loss, sig.reason,
        )
        try:
            from engine.orthogonal.fast_trend_search import fast_trend_entry_enabled

            if not fast_trend_entry_enabled():
                self._logger.info(
                    "[%s] Trend continuation signal held (FAST_TREND_ENTRY_ENABLE=0)",
                    self.symbol,
                )
                return None
        except Exception:
            return None
        if not trend_opens_enabled():
            return None
        if not bool(getattr(self, "_historical_loaded", False)):
            return None
        if self.state.position_open or self.trader.has_position:
            return None

        side = Side.LONG if sig.side == "LONG" else Side.SHORT
        evt_type = EventType.OPEN_LONG if side == Side.LONG else EventType.OPEN_SHORT
        atr_sl = float(getattr(self.trader, "atr_sl", 1.5) or 1.5)
        risk_d = abs(float(sig.entry_price) - float(sig.stop_loss))
        if risk_d <= 0:
            risk_d = atr * atr_sl
        from engine.live.open_quality import check_trend_omega_gate, coerce_omega
        om = coerce_omega(getattr(self.trader, "_cur_omega", None))
        if (not math.isfinite(om)) or om <= 0:
            self._logger.warning("[%s] TREND open fail-closed: omega missing/invalid", self.symbol)
            try:
                self._trend_cont.release_unfilled(reason="omega_unavailable")
            except Exception:
                pass
            return None
        ok_om, why_om = check_trend_omega_gate(om, side=str(getattr(sig, "side", "") or ""))
        if not ok_om:
            self._logger.warning("[%s] TREND open fail-closed: %s", self.symbol, why_om)
            try:
                self._trend_cont.release_unfilled(reason="omega_reject")
            except Exception:
                pass
            return None
        decision_revision = str(
            getattr(portfolio_decision, "state_version", "")
            or getattr(ortho_perm, "state_snapshot_version", "")
            or ""
        ).strip()
        trend_event_id = str(getattr(sig, "episode_id", "") or "").strip()
        if not trend_event_id or not decision_revision:
            self._logger.warning(
                "[%s] TREND continuation fail-closed: missing episode/revision",
                self.symbol,
            )
            try:
                self._trend_cont.release_unfilled(reason="trend_identity_missing")
            except Exception:
                pass
            return None
        # strat_risk/0.01 is legacy metadata only — never a live size.
        return TradeEvent(
            event=evt_type,
            coin=str(getattr(self.trader, "coin", "") or self.symbol.replace("USDT", "")),
            timestamp=str(getattr(bar, "timestamp", "") or ""),
            bar_index=bar_idx,
            side=side,
            entry_price=float(sig.entry_price),
            entry_price_raw=float(sig.entry_price),
            stop_loss=float(sig.stop_loss),
            risk_distance=float(risk_d),
            atr_value=float(atr),
            position_risk_pct=0.0,
            omega=om,
            signal_tier="A",
            engine_source="TREND",
            regime=effective_regime,
            breakout_price=float(getattr(sig, "breakout_price", 0.0) or 0.0),
            entry_mode=self._ortho_entry_mode_for_open(),
            sizing_source="TREND_CONTINUATION_TOPOLOGY",
            trend_event_id=trend_event_id,
            decision_revision=decision_revision,
        )

    def _build_fast_probe_event(self, bar):
        """Tiny FAST_PROBE open when CoinTrend is NONE and FAST RISK is confirmed."""
        from engine.trader import EventType, Side, TradeEvent
        from engine.orthogonal.runtime import last_permission, mark_probe
        from engine.live.open_quality import coerce_omega
        perm = last_permission(str(self.symbol or "")) or getattr(self, "_last_orthogonal_perm", None)
        if perm is None or str(perm.entry_mode or "") != "FAST_PROBE":
            return None
        want = str(perm.allowed_direction or "").upper()
        if want not in {"LONG", "SHORT"}:
            return None
        atr = float(getattr(self.trader, "_cur_atr", 0.0) or 0.0)
        if atr != atr or atr <= 0:
            return None
        px = float(getattr(bar, "close", 0.0) or 0.0)
        if px <= 0:
            return None
        sl = px - atr * 1.5 if want == "LONG" else px + atr * 1.5
        om = coerce_omega(getattr(self.trader, "_cur_omega", None))
        if (not math.isfinite(om)) or om <= 0:
            return None
        try:
            strat_risk = float(getattr(self.trader, "risk_pct", None) or 0.01 or 0.01)
        except (TypeError, ValueError):
            strat_risk = 0.01
        risk_pct = float(live_position_risk_pct(strat_risk)) * float(perm.max_position_multiplier or 0.12)
        try:
            from engine.live.open_quality import trend_probe_size_mult
            risk_pct *= float(trend_probe_size_mult(om))
        except Exception:
            pass
        side = Side.LONG if want == "LONG" else Side.SHORT
        mark_probe(str(self.symbol or ""), True)
        _eid = ""
        _rev = ""
        try:
            from engine.orthogonal.runtime import last_portfolio_decision
            _pd = last_portfolio_decision()
            if _pd is not None:
                _eid = str(getattr(_pd, "major_trend_event_id", "") or "")
                _rev = str(getattr(_pd, "state_version", "") or "")
            if _eid:
                self.trader._pending_origin_engine = "TREND"
        except Exception:
            pass
        if not _rev:
            _rev = str(getattr(perm, "state_snapshot_version", "") or "").strip()
        if not _eid:
            bar_ms = int(getattr(self, "_last_closed_kline_start_ms", 0) or 0)
            _eid = f"FAST_PROBE|{self.symbol}|{want}|{bar_ms}"
        if not _eid or not _rev:
            return None
        try:
            self.trader._pending_signal_id = f"{self.symbol}|TREND|{_eid}|{want}|major-trend-fast-v1"
            self.trader._pending_origin_engine = "TREND"
        except Exception:
            pass
        self._logger.info("[%s] FAST_PROBE %s px=%.6f sl=%.6f", self.symbol, want, px, sl)
        return TradeEvent(
            event=EventType.OPEN_LONG if want == "LONG" else EventType.OPEN_SHORT,
            coin=str(getattr(self.trader, "coin", "") or self.symbol.replace("USDT", "")),
            timestamp=str(getattr(bar, "timestamp", "") or ""),
            bar_index=int(getattr(self.trader, "_bar_idx", 0) or 0),
            side=side,
            entry_price=px,
            entry_price_raw=px,
            stop_loss=sl,
            risk_distance=abs(px - sl),
            atr_value=atr,
            position_risk_pct=float(risk_pct),
            omega=om,
            signal_tier="A",
            engine_source="TREND",
            regime="FAST_PROBE",
            breakout_price=px,
            entry_mode="FAST_PROBE",
            sizing_source="TREND_CONTINUATION_TOPOLOGY",
            trend_event_id=_eid,
            decision_revision=_rev,
        )

    async def try_major_trend_fast_probe(self, snap: Any) -> bool:
        """Tick-path FAST_PROBE: do not wait for a closed 3m/15m/4H bar."""
        from types import SimpleNamespace
        from engine.trader import EventType

        if not bool(getattr(self, "_historical_loaded", False)):
            return False
        if self.state.position_open or self.trader.has_position:
            return False
        if getattr(self.trader, "mr_entry_reserved", lambda: False)():
            return False
        px = 0.0
        try:
            px = float(getattr(self.state, "last_price", 0.0) or 0.0)
        except Exception:
            px = 0.0
        if px <= 0:
            try:
                px = float(getattr(self.trader, "_cur_price", 0.0) or 0.0)
            except Exception:
                px = 0.0
        if px <= 0:
            return False
        bar = SimpleNamespace(
            open=px, high=px, low=px, close=px, volume=0.0, timestamp="",
        )
        evt = self._build_fast_probe_event(bar)
        if evt is None:
            return False
        if getattr(evt, "event", None) not in (EventType.OPEN_LONG, EventType.OPEN_SHORT):
            return False
        from engine.live.exec_safety import last_mile_trend_open_blocked
        want = "LONG" if evt.event == EventType.OPEN_LONG else "SHORT"
        blocked, why = last_mile_trend_open_blocked(
            side=want,
            engine_source=str(getattr(evt, "engine_source", "") or "TREND"),
            entry_mode=str(getattr(evt, "entry_mode", "") or "FAST_PROBE"),
            symbol=str(self.symbol or ""),
        )
        if blocked:
            self._logger.warning("[%s] MAJOR_TREND FAST_PROBE blocked: %s", self.symbol, why)
            return False
        self._logger.info(
            "[%s] MAJOR_TREND FAST_PROBE event=%s",
            self.symbol, getattr(snap, "event_id", ""),
        )
        await self._handle_open(evt)
        return bool(getattr(self, "_open_intent_persisted", False))

    async def try_trend_engine_entry(self, mandate: Any, leg: Any, *, signal_id: str = "") -> bool:
        """Independent Trend Engine open: no 15m/4H/MR confirm, no STRONG_* wait."""
        from engine.live.open_quality import coerce_omega

        if self.state.position_open or self.trader.has_position:
            return False
        if getattr(self.trader, "mr_entry_reserved", lambda: False)():
            return False
        px = 0.0
        try:
            px = float(getattr(self.state, "last_price", 0.0) or 0.0)
        except Exception:
            px = 0.0
        if px <= 0:
            try:
                px = float(getattr(self.trader, "_cur_price", 0.0) or 0.0)
            except Exception:
                px = 0.0
        if px <= 0:
            return False
        want = str(getattr(leg, "side", "") or getattr(mandate, "direction", "") or "").upper()
        if want not in {"LONG", "SHORT"}:
            return False
        inv = max(0.004, float(getattr(leg, "invalidation_pct", 0.012) or 0.012))
        sl = px * (1.0 - inv) if want == "LONG" else px * (1.0 + inv)
        om = coerce_omega(getattr(self.trader, "_cur_omega", None))
        if (not math.isfinite(om)) or om <= 0:
            om = 2.0
        try:
            ntl = float(getattr(leg, "position_notional", 0.0) or 0.0)
        except (TypeError, ValueError):
            ntl = 0.0
        lev = int(getattr(leg, "requested_exchange_leverage", 0) or getattr(mandate, "minimum_exchange_leverage", 20) or 20)
        eid = str(getattr(mandate, "trend_event_id", "") or "")
        rev = str(getattr(mandate, "decision_id", "") or "")
        if ntl <= 0 or not eid or not rev:
            self._logger.warning(
                "[%s] TREND_ENGINE sizing denied: notional=%.2f event=%s rev=%s",
                self.symbol, ntl, eid, rev,
            )
            return False
        sid = str(signal_id or "").strip()
        if sid:
            self.trader._pending_signal_id = sid
            self.trader._pending_origin_engine = "TREND"
        stage = str(getattr(leg, "stage", "") or "FAST_ENTRY")
        self._logger.info(
            "[%s] TREND_ENGINE %s stage=%s event=%s px=%.6f sl=%.6f notional=%.2f lev=%s",
            self.symbol, want, stage, eid, px, sl, ntl, lev,
        )
        evt = TradeEvent(
            event=EventType.OPEN_LONG if want == "LONG" else EventType.OPEN_SHORT,
            coin=str(getattr(self.trader, "coin", "") or self.symbol.replace("USDT", "")),
            timestamp="",
            bar_index=int(getattr(self.trader, "_bar_idx", 0) or 0),
            side=Side.LONG if want == "LONG" else Side.SHORT,
            entry_price=px,
            entry_price_raw=px,
            stop_loss=sl,
            risk_distance=abs(px - sl),
            atr_value=abs(px - sl),
            position_risk_pct=0.0,
            omega=om,
            signal_tier="A",
            engine_source="TREND",
            regime="MARKET_TREND_CLUSTER",
            breakout_price=px,
            entry_mode=stage,
            target_notional_usd=ntl,
            target_leverage=int(lev),
            sizing_source="TREND_CAPITAL_ALLOCATOR",
            trend_event_id=eid,
            decision_revision=rev,
        )
        await self._handle_open(evt)
        return bool(getattr(self, "_open_intent_persisted", False))

    def _ortho_entry_mode_for_open(self) -> str:
        try:
            perm = getattr(self, "_last_orthogonal_perm", None)
            if perm is None:
                from engine.orthogonal.runtime import last_permission
                perm = last_permission(str(self.symbol or ""))
            if perm is not None:
                return str(perm.entry_mode or "")
        except Exception:
            pass
        return ""

    def _ortho_unknown_only(self, perm) -> bool:
        codes = set(getattr(perm, "reason_codes", ()) or ())
        return (
            ("coin_unknown_block_new" in codes)
            or ("breadth_unknown_block_new" in codes)
            or ("BTC_DATA_UNKNOWN" in codes)
            or ("POSITION_PROVENANCE_UNKNOWN" in codes)
        )

    def _maybe_ortho_directive_close(self, bar):
        """Existing-position EXIT/REDUCE from OrthogonalPermission. Never flatten on UNKNOWN."""
        from engine.orthogonal.constants import enforce_enabled
        if not enforce_enabled():
            return None
        act = getattr(self, "_ortho_pending_exit", None)
        self._ortho_pending_exit = None
        if not act:
            return None
        if not (self.state.position_open or self.trader.has_position):
            return None
        from engine.trader import EventType, TradeEvent
        pos = getattr(self.trader, "_position", None)
        if pos is not None and not bool(getattr(pos, "confirmed", False)):
            return None
        side = getattr(pos, "side", None) if pos is not None else None
        ratio = float(act.get("close_ratio") or 1.0)
        if ratio <= 0:
            return None
        px = float(getattr(bar, "close", 0.0) or 0.0)
        et = EventType.CLOSE_LOGIC_KILL if ratio >= 0.999 else EventType.REDUCE_PRINCIPAL_OUT
        try:
            perm = getattr(self, "_last_orthogonal_perm", None)
            why = ",".join(getattr(perm, "reason_codes", ()) or ())[:280]
            self._logger.warning(
                "[%s] ORTHO %s flatten=%s ratio=%.2f %s",
                self.symbol,
                act.get("directive"),
                act.get("flatten"),
                ratio,
                why or str(act.get("reason") or ""),
            )
        except Exception:
            pass
        entry = float(getattr(pos, "entry_price", 0.0) or 0.0) if pos is not None else 0.0
        entry_raw = float(getattr(pos, "entry_price_raw", 0.0) or entry) if pos is not None else 0.0
        sl = float(getattr(pos, "stop_loss", 0.0) or 0.0) if pos is not None else 0.0
        risk = float(getattr(pos, "risk_distance", 0.0) or 0.0) if pos is not None else 0.0
        hold = 0
        if pos is not None:
            try:
                hold = max(0, int(getattr(self.trader, "_bar_idx", 0) or 0) - int(getattr(pos, "entry_bar", 0) or 0))
            except (TypeError, ValueError):
                hold = 0
        return TradeEvent(
            event=et,
            coin=str(getattr(self.trader, "coin", "") or self.symbol.replace("USDT", "")),
            timestamp=str(getattr(bar, "timestamp", "") or ""),
            bar_index=int(getattr(self.trader, "_bar_idx", 0) or 0),
            side=side,
            entry_price=entry,
            entry_price_raw=entry_raw,
            stop_loss=sl,
            risk_distance=risk,
            close_price=px,
            close_ratio=ratio,
            hold_bars=hold,
            best_r=float(getattr(pos, "best_r", 0.0) or 0.0) if pos is not None else 0.0,
            engine_source=str(getattr(pos, "engine_source", "") or "TREND") if pos is not None else "TREND",
            entry_mode=str(getattr(pos, "entry_mode", "") or "") if pos is not None else "",
        )

    async def _pre_open_checks(self, evt: TradeEvent, *, evt_side: str, symbol_upper: str, state_dir: Path) -> bool:
        from engine.orthogonal.constants import btc_open_block_reason
        from engine.live.exec_safety import new_opens_disabled as _dno
        from engine.permission.shadow import (
            constraint_flags_from_legacy_why,
            record_open_permission_shadow,
        )

        facts: dict = {
            "legacy_ok": False,
            "legacy_why": "",
            "quality_ok": True,
            "quality_reason": "",
            "capacity_ok": True,
            "capacity_reason": "",
            "portfolio_ok": True,
            "portfolio_reason": "",
            "max_notional": 0.0,
            "max_leverage": float(getattr(self, "leverage", 0) or 0),
            "size_multiplier": 1.0,
            "position_slots": 0,
        }
        orig_record = self._record_open_signal

        def _tap(evt2, action, reason=""):
            if str(action or "") == "rejected":
                facts["legacy_ok"] = False
                facts["legacy_why"] = str(reason or "")
                facts.update(constraint_flags_from_legacy_why(str(reason or "")))
            return orig_record(evt2, action, reason)

        self._record_open_signal = _tap  # type: ignore[method-assign]
        try:
            return await self._pre_open_checks_inner(
                evt, evt_side=evt_side, symbol_upper=symbol_upper, state_dir=state_dir, facts=facts
            )
        finally:
            self._record_open_signal = orig_record
            if bool(facts.get("legacy_ok")):
                facts["legacy_why"] = str(facts.get("legacy_why") or "OK")
            try:
                record_open_permission_shadow(
                    symbol=symbol_upper,
                    evt=evt,
                    side=str(evt_side or ""),
                    legacy_ok=bool(facts.get("legacy_ok")),
                    legacy_why=str(facts.get("legacy_why") or ""),
                    state_dir=state_dir,
                    event_mode=str(getattr(self, "event_mode", "") or "NORMAL"),
                    disable_new_opens=bool(_dno()),
                    quality_ok=bool(facts.get("quality_ok", True)),
                    quality_reason=str(facts.get("quality_reason") or ""),
                    capacity_ok=bool(facts.get("capacity_ok", True)),
                    capacity_reason=str(facts.get("capacity_reason") or ""),
                    portfolio_ok=bool(facts.get("portfolio_ok", True)),
                    portfolio_reason=str(facts.get("portfolio_reason") or ""),
                    max_notional=float(facts.get("max_notional") or 0.0),
                    max_leverage=float(facts.get("max_leverage") or 0.0),
                    size_multiplier=float(facts.get("size_multiplier") or 1.0),
                    position_slots=int(facts.get("position_slots") or 0),
                )
            except Exception as _e_sh:
                EXCEPTION_LOG.record("pre_open.open_permission_shadow", _e_sh)

    async def _pre_open_checks_inner(
        self,
        evt: TradeEvent,
        *,
        evt_side: str,
        symbol_upper: str,
        state_dir: Path,
        facts: dict,
    ) -> bool:
        from engine.orthogonal.constants import btc_open_block_reason

        pause_action = ""
        try:
            from engine.live.impulse_switch_pause import candidate_action
            pause_action = candidate_action(
                str(getattr(evt, "entry_source", "") or ""),
                str(evt_side or ""),
                str(getattr(evt, "impulse_switch_side", "") or ""),
            )
        except Exception as _e_pause:
            EXCEPTION_LOG.record("pre_open.impulse_switch_pause", _e_pause)
            pause_action = ""
        if pause_action == "would_pause":
            try:
                from engine.live.impulse_switch_pause import record_pause
                record_pause(
                    signal_id=str(getattr(self.trader, "_pending_signal_id", "") or "") or f"{symbol_upper}|{evt_side}",
                    symbol=symbol_upper,
                    side=str(evt_side or ""),
                    entry_source=str(getattr(evt, "entry_source", "") or ""),
                    switch_side=str(getattr(evt, "impulse_switch_side", "") or ""),
                    path="pre_open",
                    planned_risk_pct=float(getattr(evt, "position_risk_pct", 0.0) or 0.0),
                    state_dir=state_dir,
                    would_pause=True,
                )
            except Exception as _e_would:
                EXCEPTION_LOG.record("pre_open.impulse_switch_would_pause", _e_would)
        if pause_action == "pause":
            sid = str(getattr(self.trader, "_pending_signal_id", "") or "")
            try:
                from engine.live.impulse_switch_pause import record_pause
                from engine.live.confirm_queue import drop_item
                record_pause(
                    signal_id=sid or f"{symbol_upper}|{evt_side}",
                    symbol=symbol_upper,
                    side=str(evt_side or ""),
                    entry_source=str(getattr(evt, "entry_source", "") or ""),
                    switch_side=str(getattr(evt, "impulse_switch_side", "") or ""),
                    path="pre_open",
                    planned_risk_pct=float(getattr(evt, "position_risk_pct", 0.0) or 0.0),
                    state_dir=state_dir,
                )
                if sid:
                    drop_item(sid, state_dir)
            except Exception as _e_pause_rec:
                EXCEPTION_LOG.record("pre_open.impulse_switch_pause_record", _e_pause_rec)
            self._logger.warning("[%s] BLOCKED impulse-switch aligned open", self.symbol)
            self._record_open_signal(evt, "rejected", "IMPULSE_SWITCH_PAUSE")
            self.trader.abort_open(force=True)
            return False

        blocked_mode, mode_why = self._event_mode_blocks_open()
        if blocked_mode:
            self._logger.warning("[%s] BLOCKED: %s", self.symbol, mode_why)
            self._record_open_signal(evt, "rejected", mode_why)
            self.trader.abort_open()
            return False
        btc_why = btc_open_block_reason(symbol_upper)
        if btc_why:
            self._logger.warning("[%s] BLOCKED: %s", self.symbol, btc_why)
            self._record_open_signal(evt, "rejected", btc_why)
            self.trader.abort_open()
            return False
        try:
            cli = getattr(self, "client", None)
            blocked = False
            if cli is not None and hasattr(cli, "ensure_time_safe_for_open"):
                blocked = not bool(await cli.ensure_time_safe_for_open())
            elif cli is not None and hasattr(cli, "clock_skew_blocks_new_opens"):
                blocked = bool(cli.clock_skew_blocks_new_opens())
            else:
                from exchange.binance_client import BinanceClient as _BC
                blocked = bool(getattr(_BC, "_clock_skew_blocks_open", False))
            if blocked:
                why = str(getattr(cli, "_clock_skew_reason", "") or "TIME_SYNC_UNSAFE")
                self._logger.warning("[%s] BLOCKED: %s", self.symbol, why)
                self._record_open_signal(evt, "rejected", why)
                self.trader.abort_open()
                return False
        except Exception as _e:
            EXCEPTION_LOG.record("pre_open.clock_skew", _e)
        from engine.live.open_quality import (
            coerce_omega,
            evaluate_open_quality,
            evaluate_trend_open_quality,
        )
        from engine.live.position_caps import (
            acquire_open_permit,
            clear_closing,
            count_open,
            count_same_dir,
            list_open_positions,
            mark_closing,
            max_same_direction,
            max_total_positions,
            normalize_side,
            release_open_slot,
        )
        from engine.position_rotation import collect_open_metrics, decide_rotation, rotation_enabled

        MAX_TOTAL = max_total_positions()
        MAX_SAME_DIR = max_same_direction()
        facts["position_slots"] = int(MAX_TOTAL or 0)
        sw = self.state_writer
        side_n = normalize_side(evt_side) or str(evt_side or "").upper()
        src0 = str(getattr(evt, "engine_source", "") or "").upper().strip()
        try:
            from engine.orthogonal.directional_guard import check_open as _p0_open, check_trend_invalidation
            ok_g, why_g = _p0_open(
                side=side_n,
                engine_source=src0,
                entry_mode=str(getattr(evt, "entry_mode", "") or ""),
                is_add=False,
            )
            try:
                from engine.orthogonal.mr_premise_ledger import record_attempt
                record_attempt(
                    symbol=str(self.symbol or ""),
                    side=side_n,
                    blocked=not bool(ok_g),
                    reason=str(why_g or ""),
                    entry=float(getattr(evt, "entry_price", 0.0) or 0.0),
                    h4=float(getattr(self.trader, "_cur_h_max_4h", 0.0) or 0.0),
                    l4=float(getattr(self.trader, "_cur_l_min_4h", 0.0) or 0.0),
                    bar_ts_ms=int(getattr(self.trader, "_cur_ts_ms", 0) or 0),
                    engine_source=src0,
                    omega=float(getattr(evt, "omega", 0.0) or 0.0),
                )
            except Exception:
                pass
            if not ok_g:
                self._logger.warning("[%s] BLOCKED P0 guard: %s", self.symbol, why_g)
                self._record_open_signal(evt, "rejected", why_g)
                self.trader.abort_open()
                return False
            if src0 == "TREND":
                ok_i, why_i = check_trend_invalidation(
                    side=side_n,
                    entry_price=float(getattr(evt, "entry_price", 0.0) or 0.0),
                    stop_loss=float(getattr(evt, "stop_loss", 0.0) or 0.0),
                    engine_source=src0,
                )
                if not ok_i:
                    self._logger.warning("[%s] BLOCKED P0 invalidation: %s", self.symbol, why_i)
                    self._record_open_signal(evt, "rejected", why_i)
                    self.trader.abort_open()
                    return False
        except Exception as _e:
            EXCEPTION_LOG.record("pre_open.p0_guard", _e)
            try:
                from engine.orthogonal.directional_guard import guard_enabled as _p0_on
                if _p0_on():
                    self._record_open_signal(evt, "rejected", "P0Guard_Exception")
                    self.trader.abort_open()
                    return False
            except Exception:
                self._record_open_signal(evt, "rejected", "P0Guard_Exception")
                self.trader.abort_open()
                return False
        rs_filter_enabled = str(
            os.environ.get("V5_RELATIVE_STRENGTH_OPEN_FILTER", "0") or "0"
        ).strip().lower() in {"1", "true", "yes", "on"}
        if rs_filter_enabled:
            try:
                from engine.orthogonal.relative_strength import open_filter

                ok_rs, why_rs = open_filter(
                    symbol_upper, side_n, enabled=True,
                )
                if not ok_rs:
                    self._logger.warning(
                        "[%s] BLOCKED relative-strength selection: %s",
                        self.symbol,
                        why_rs,
                    )
                    self._record_open_signal(evt, "rejected", why_rs)
                    self.trader.abort_open()
                    return False
            except Exception as _e:
                EXCEPTION_LOG.record("pre_open.relative_strength", _e)
                self._record_open_signal(
                    evt, "rejected", "RELATIVE_STRENGTH_CHECK_FAILED",
                )
                self.trader.abort_open()
                return False
        try:
            from engine.live.position_caps import positions_book_unknown
            if positions_book_unknown(sw):
                self._logger.warning("[%s] BLOCKED: POSITIONS_UNKNOWN", self.symbol)
                self._record_open_signal(evt, "rejected", "POSITIONS_UNKNOWN")
                self.trader.abort_open()
                return False
        except Exception as _e:
            EXCEPTION_LOG.record("pre_open.positions_unknown", _e)
        if sw is None:
            facts["legacy_ok"] = True
            facts["legacy_why"] = "OK"
            return True

        side_n = normalize_side(evt_side) or str(evt_side or "").upper()
        new_omega = coerce_omega(getattr(evt, "omega", None))
        if not math.isfinite(new_omega):
            new_omega = coerce_omega(getattr(self.trader, "_cur_omega", None))

        # 日亏熔断（按权益回撤，避免 trades 漏记导致不触发）
        try:
            tripped, d_pct = _check_daily_loss_breaker(sw)
            if tripped:
                self._logger.warning("[%s] BLOCKED: DailyLossBreaker pct=%.2f", self.symbol, d_pct)
                self._record_open_signal(evt, "rejected", f"DailyLossBreaker({d_pct:.2f}%)")
                self.trader.abort_open()
                return False
        except Exception as _e:
            EXCEPTION_LOG.record("pre_open.daily_loss_breaker", _e)
            try:
                from engine.live.risk_guards import risk_fail_closed
                if risk_fail_closed():
                    self._record_open_signal(evt, "rejected", "DailyLossBreaker:CheckFailed")
                    self.trader.abort_open()
                    return False
            except Exception:
                pass

        try:
            from engine.live.risk_guards import (
                apply_kill_switch_event_state,
                kill_switch_blocks_opens,
            )

            ks_block, ks_reason = kill_switch_blocks_opens(state_writer=sw, state_dir=state_dir)
            if ks_block:
                apply_kill_switch_event_state(state_dir=state_dir, reason=ks_reason)
                self._logger.warning("[%s] BLOCKED kill switch: %s", self.symbol, ks_reason)
                self._record_open_signal(evt, "rejected", f"KillSwitch:{ks_reason}")
                self.trader.abort_open()
                return False
        except Exception as _e:
            EXCEPTION_LOG.record("pre_open.kill_switch", _e)
            try:
                from engine.live.risk_guards import risk_fail_closed
                if risk_fail_closed():
                    self._record_open_signal(evt, "rejected", "KillSwitch:CheckFailed")
                    self.trader.abort_open()
                    return False
            except Exception:
                pass

        # Regime overlay：UNKNOWN 仍 fail-closed。CONSERVATIVE 在 Portfolio ENFORCE 下由组合层消费。
        try:
            from engine.regime_trace import regime_enforce_should_block

            blocked_reg, reg_reason = regime_enforce_should_block(state_dir=state_dir)
            if blocked_reg:
                self._logger.warning("[%s] BLOCKED regime conservative: %s", self.symbol, reg_reason)
                self._record_open_signal(evt, "rejected", reg_reason)
                self.trader.abort_open()
                return False
        except Exception as _e:
            EXCEPTION_LOG.record("pre_open.regime_conservative", _e)

        # 开仓质量：omega + FLAT/逆势门槛 + 同币止损冷却（抬胜率）
        # TREND 仍走 RegimeRouter，但需满足 trend 专用 omega/逆势/冷却门槛。
        src0 = str(getattr(evt, "engine_source", "") or "").upper().strip()
        new_tier = str(
            getattr(evt, "signal_tier", "") or getattr(self.trader, "signal_tier", "") or ""
        ).upper() or "B"
        try:
            btc_bias = str(BTCDirectionManager.get_trend_bias() or "FLAT")
        except Exception:
            btc_bias = "FLAT"
        try:
            symbol_bias = str(
                getattr(self.trader, "get_symbol_bias", lambda: "FLAT")() or "FLAT"
            )
        except Exception:
            symbol_bias = "FLAT"
        resume_ok = False
        try:
            from engine.orthogonal.directional_guard import live_open_bias_side
            from engine.orthogonal.resume_burst import resume_side as _resume_side

            flags = list(getattr(self.trader, "_resume_up", []) or [])
            prev_up = flags[-2] if len(flags) >= 2 else None
            this_up = flags[-1] if flags else None
            vols = list(getattr(self.trader, "_resume_vols", []) or [])
            resume_ok = _resume_side(live_open_bias_side(), prev_up, this_up, vols) == side_n
        except Exception:
            resume_ok = False
        if src0 != "TREND":
            pending_om = coerce_omega(getattr(self.trader, "_pending_omega", None))
            ok_q, q_reason = evaluate_open_quality(
                new_omega,
                symbol=symbol_upper,
                side=side_n,
                tier=new_tier,
                btc_bias=btc_bias,
                symbol_bias=symbol_bias,
                pending_omega=pending_om,
                engine_source=src0,
                resume_with_trend=resume_ok,
            )
            if not ok_q:
                self._logger.warning("[%s] BLOCKED open quality: %s omega=%.3f", self.symbol, q_reason, new_omega)
                self._record_open_signal(evt, "rejected", f"OpenQuality:{q_reason}")
                self.trader.abort_open()
                return False
        else:
            decision_ok = False
            try:
                from engine.orthogonal.runtime import last_decision_v2
                from engine.trend.mandate import decision_authorizes_trend_open
                decision_ok = decision_authorizes_trend_open(last_decision_v2())
            except Exception:
                decision_ok = False
            if not decision_ok:
                pending_om = coerce_omega(getattr(self.trader, "_pending_omega", None))
                mt_active = False
                try:
                    from engine.orthogonal.runtime import last_portfolio_decision
                    _pd = last_portfolio_decision()
                    _raw = str(getattr(_pd, "raw_regime", "") or "") if _pd is not None else ""
                    _mst = str(getattr(_pd, "major_trend_state", "") or "") if _pd is not None else ""
                    mt_active = _raw.startswith("MAJOR_TREND") or _mst.startswith("MAJOR_TREND")
                except Exception:
                    mt_active = False
                ok_q, q_reason = evaluate_trend_open_quality(
                    new_omega,
                    symbol=symbol_upper,
                    side=side_n,
                    btc_bias=btc_bias,
                    symbol_bias=symbol_bias,
                    pending_omega=pending_om,
                    major_trend=mt_active,
                )
                if not ok_q:
                    self._logger.warning("[%s] BLOCKED trend open quality: %s omega=%.3f", self.symbol, q_reason, new_omega)
                    self._record_open_signal(evt, "rejected", f"TrendOpenQuality:{q_reason}")
                    self.trader.abort_open()
                    return False

        # SPES v6 P2/P3: Adaptive Strategy Router — MR only in RANGE; TREND uses trend_allowed.
        try:
            from engine.regime_router import (
                decision_from_trader,
                evaluate_mr_open_from_trader,
                trend_opens_enabled,
            )
            px = float(getattr(evt, "entry_price", 0.0) or getattr(self.state, "last_price", 0.0) or 0.0)
            src = str(getattr(evt, "engine_source", "") or "").upper().strip()
            if src == "TREND":
                skip_router = False
                try:
                    from engine.orthogonal.runtime import last_decision_v2
                    from engine.trend.mandate import decision_authorizes_trend_open
                    skip_router = decision_authorizes_trend_open(last_decision_v2())
                except Exception:
                    skip_router = False
                if skip_router:
                    self._logger.info(
                        "[%s] TrendEngine authorized by Decision v2; skip RegimeRouter STRONG_*",
                        self.symbol,
                    )
                else:
                    from engine.regime_router import check_trend_open_allowed
                    d = decision_from_trader(
                        self.trader, symbol=symbol_upper, price=px, btc_bias=btc_bias,
                    )
                    ok_tr, why = check_trend_open_allowed(d)
                    from engine.orthogonal.constants import enforce_enabled as _oenf
                    if not ok_tr and (not _oenf()):
                        self._logger.warning("[%s] BLOCKED trend open: %s", self.symbol, why)
                        self._record_open_signal(evt, "rejected", why)
                        self.trader.abort_open()
                        return False
                    if ok_tr:
                        self._logger.info(
                            "[%s] RegimeRouter TREND ok regime=%s score=%.3f",
                            self.symbol, getattr(d, "regime", ""), getattr(d, "score", 0.0),
                        )
                    elif _oenf():
                        self._logger.info("[%s] RegimeRouter TREND shadow-deny kept; ENFORCE will decide", self.symbol)
            else:
                ok_rr, rr_reason, rr_dec = evaluate_mr_open_from_trader(
                    self.trader,
                    symbol=symbol_upper,
                    price=px,
                    btc_bias=btc_bias,
                )
                from engine.orthogonal.constants import enforce_enabled as _oenf2
                if not ok_rr and (not _oenf2()):
                    self._logger.warning(
                        "[%s] BLOCKED regime router: %s side=%s",
                        self.symbol, rr_reason, side_n,
                    )
                    self._record_open_signal(evt, "rejected", rr_reason)
                    self.trader.abort_open()
                    return False
                if rr_dec is not None:
                    self._logger.info(
                        "[%s] RegimeRouter ok regime=%s score=%.3f mr=%s trend=%s",
                        self.symbol, rr_dec.regime, rr_dec.score, rr_dec.mr_allowed, rr_dec.trend_allowed,
                    )
        except Exception as _e:
            EXCEPTION_LOG.record("pre_open.regime_router", _e)
            # Fail-closed when router gates are armed — do not silently skip.
            try:
                from engine.regime_router import enforce_enabled, trend_opens_enabled
                src_e = str(getattr(evt, "engine_source", "") or "").upper().strip()
                if (src_e == "TREND" and trend_opens_enabled()) or (src_e != "TREND" and enforce_enabled()):
                    self._logger.warning("[%s] BLOCKED regime router exception (fail-closed)", self.symbol)
                    self._record_open_signal(evt, "rejected", "RegimeRouter_Exception")
                    self.trader.abort_open()
                    return False
            except Exception:
                pass

        # Orthogonal ENFORCE: consume permission for NEW opens. Fail-closed. Old router already ran (shadow).
        try:
            from engine.orthogonal.constants import enforce_enabled as _oenf3
            if _oenf3():
                from engine.orthogonal.live_gate import consume_or_fail_closed
                from engine.orthogonal.runtime import last_permission
                perm = last_permission(symbol_upper) or getattr(self, "_last_orthogonal_perm", None)
                src_o = str(getattr(evt, "engine_source", "") or "").upper().strip() or "MR"
                ok_o, why_o = consume_or_fail_closed(perm, engine=src_o, side=side_n, is_add=False)
                if not ok_o:
                    self._logger.warning("[%s] BLOCKED orthogonal: %s", self.symbol, why_o)
                    self._record_open_signal(evt, "rejected", why_o)
                    self.trader.abort_open()
                    return False
                if perm is not None:
                    try:
                        from engine.trend.capital import TREND_STAGES
                        cur_mode = str(getattr(evt, "entry_mode", "") or "")
                        if (
                            cur_mode.upper() == "P0_ALIGNED_MR"
                            and not str(getattr(evt, "entry_source", "") or "")
                        ):
                            evt.entry_source = "P0_ALIGNED_MR"
                        if cur_mode not in TREND_STAGES:
                            setattr(evt, "entry_mode", str(perm.entry_mode or ""))
                        risk = float(getattr(evt, "position_risk_pct", 0.0) or 0.0)
                        if (
                            cur_mode not in TREND_STAGES
                            and risk > 0
                            and float(perm.max_position_multiplier or 0.0) > 0
                        ):
                            evt.position_risk_pct = risk * float(perm.max_position_multiplier)
                    except Exception:
                        pass
        except Exception as _e:
            EXCEPTION_LOG.record("pre_open.orthogonal", _e)
            try:
                from engine.orthogonal.constants import enforce_enabled as _oenf4
                if _oenf4():
                    self._logger.warning("[%s] BLOCKED orthogonal exception (fail-closed)", self.symbol)
                    self._record_open_signal(evt, "rejected", "Orthogonal_Exception")
                    self.trader.abort_open()
                    return False
            except Exception:
                pass

        try:
            allow_dir = Path(getattr(sw, "_dir", "") or os.environ.get("V5_STATE_DIR", "") or "")
            allow_path = allow_dir / "open_allow_symbols.json" if allow_dir else None
            allow = _load_open_allow_symbols(allow_dir) if allow_dir else None
            if allow_path is not None and allow_path.exists() and allow is None:
                from engine.live.risk_guards import risk_fail_closed
                if risk_fail_closed():
                    self._logger.warning("[%s] BLOCKED: open_allow_symbols load failed (fail-closed)", self.symbol)
                    self._record_open_signal(evt, "rejected", "OpenAllowListLoadFailed")
                    self.trader.abort_open()
                    return False
            if allow and symbol_upper not in allow:
                self._logger.warning("[%s] BLOCKED: not in open_allow_symbols", self.symbol)
                self._record_open_signal(evt, "rejected", f"NotInAllowlist({symbol_upper})")
                self.trader.abort_open()
                return False
        except Exception as _e:
            EXCEPTION_LOG.record("pre_open.allowlist", _e)
            try:
                from engine.live.risk_guards import risk_fail_closed
                if risk_fail_closed():
                    self._record_open_signal(evt, "rejected", "OpenAllowListCheckFailed")
                    self.trader.abort_open()
                    return False
            except Exception:
                pass

        # Protection capacity is an open precondition. -4045 must fail the permit.
        try:
            from engine.live.protection_slots import (
                blocks_new_cluster_risk,
                can_reserve_protection,
                refresh_exchange_algo_count,
            )

            blocked_u, why_u = blocks_new_cluster_risk()
            if blocked_u:
                self._logger.warning("[%s] BLOCKED unprotected inventory: %s", self.symbol, why_u)
                self._record_open_signal(evt, "rejected", why_u)
                self.trader.abort_open()
                return False
            if self.client is not None:
                try:
                    algo_timeout_s = float(
                        os.environ.get("V5_PREOPEN_ALGO_COUNT_TIMEOUT_S", "4") or 4
                    )
                except (TypeError, ValueError):
                    algo_timeout_s = 4.0
                refreshed, refresh_reason = await refresh_exchange_algo_count(
                    self.client, timeout_s=algo_timeout_s,
                )
                if not refreshed:
                    self._logger.warning(
                        "[%s] pre-open algo count refresh failed: %s; using fresh cache or fail-closed",
                        self.symbol,
                        refresh_reason,
                    )
            ok_slot, slot_reason = can_reserve_protection(symbol_upper)
            if not ok_slot:
                self._logger.warning("[%s] BLOCKED protection capacity: %s", self.symbol, slot_reason)
                self._record_open_signal(evt, "rejected", slot_reason)
                self.trader.abort_open()
                return False
        except Exception as _e:
            EXCEPTION_LOG.record("pre_open.protection_slots", _e)
            self._record_open_signal(evt, "rejected", "STOP_CAPACITY_UNKNOWN:check_failed")
            self.trader.abort_open()
            return False

        # MR same-direction risk cluster (stop-dollar budget, not slot count).
        src_cluster = str(getattr(evt, "engine_source", "") or "").upper().strip() or "MR"
        new_stop_risk = 0.0
        try:
            from engine.live.mr_cluster import evaluate_mr_cluster, planned_stop_risk_usd

            wallet_now = 0.0
            try:
                bal = getattr(getattr(sw, "_state", None), "balance", None)
                wallet_now = float(getattr(bal, "total_balance", 0.0) or 0.0) if bal else 0.0
            except (TypeError, ValueError, AttributeError):
                wallet_now = 0.0
            lev_now = 0
            try:
                lev_now = int(getattr(evt, "target_leverage", 0) or getattr(self, "leverage", 0) or 0)
            except (TypeError, ValueError):
                lev_now = 0
            from engine.orthogonal.directional_guard import open_risk_multiplier

            risk_mult = float(open_risk_multiplier(evt))
            new_stop_risk = planned_stop_risk_usd(
                entry=float(getattr(evt, "entry_price", 0.0) or 0.0),
                stop=float(getattr(evt, "stop_loss", 0.0) or 0.0),
                qty=float(getattr(evt, "target_quantity", 0.0) or 0.0),
                wallet=wallet_now,
                leverage=lev_now,
                cap_to_unit=True,
                risk_mult=risk_mult,
            )
            ok_c, why_c = evaluate_mr_cluster(
                symbol=symbol_upper,
                side=side_n,
                engine=src_cluster,
                new_stop_risk=new_stop_risk,
                state_writer=sw,
                wallet=wallet_now,
                entry=float(getattr(evt, "entry_price", 0.0) or 0.0),
                stop=float(getattr(evt, "stop_loss", 0.0) or 0.0),
                leverage=lev_now,
                risk_mult=risk_mult,
            )
            if not ok_c:
                self._logger.warning("[%s] BLOCKED MR cluster: %s", self.symbol, why_c)
                self._record_open_signal(evt, "rejected", why_c)
                self.trader.abort_open()
                return False
        except Exception as _e:
            EXCEPTION_LOG.record("pre_open.mr_cluster", _e)
            if src_cluster != "TREND":
                self._record_open_signal(evt, "rejected", "MrCluster:check_failed")
                self.trader.abort_open()
                return False

        # WEAK reverse cap=1: reject before rotation so we never cull aligned to open a 2nd reverse.
        try:
            from engine.live.open_quality import check_weak_bias_counter_cap, weak_bias_counter_side

            counter_side = weak_bias_counter_side()
            if counter_side and side_n == counter_side:
                n_ct = sum(
                    1 for s, d in list_open_positions(sw)
                    if s != symbol_upper and d == counter_side
                )
                ok_cap, why_cap = check_weak_bias_counter_cap(side_n, counter_open_n=n_ct)
                if not ok_cap:
                    self._logger.warning("[%s] BLOCKED: %s", self.symbol, why_cap)
                    self._record_open_signal(evt, "rejected", why_cap)
                    self.trader.abort_open()
                    return False
        except Exception as _e:
            EXCEPTION_LOG.record("pre_open.weak_bias_counter_cap", _e)

        # Final legal-candidate ordering. This stage cannot create a signal:
        # only candidates that passed every permission/risk gate above enter
        # the short batch, and normal atomic position caps still run below.
        try:
            from engine.live.open_selection import choose_open_candidate
            from engine.live.portfolio_risk_budget import is_trend_class

            total_now = count_open(sw)
            same_now = count_same_dir(sw, side_n)
            total_free = max(0, int(MAX_TOTAL) - int(total_now))
            same_free = max(0, int(MAX_SAME_DIR) - int(same_now))
            selection_slots = max(1, min(total_free, same_free))
            decision_bar_ms = int(getattr(self.trader, "_cur_ts_ms", 0) or 0)
            if decision_bar_ms <= 0:
                decision_bar_ms = int(time.time() * 1000 // 180_000 * 180_000)
            ok_sel, why_sel = await choose_open_candidate(
                state_dir=state_dir,
                symbol=symbol_upper,
                side=side_n,
                bar_ts_ms=decision_bar_ms,
                slots=selection_slots,
                allow_fill=not is_trend_class(getattr(evt, "engine_source", ""), getattr(evt, "entry_mode", "")),
            )
            if ok_sel and str(why_sel).startswith("RS_SELECTION_FILL"):
                setattr(evt, "rs_fill", True)
                setattr(self.trader, "_pending_rs_fill", True)
                try:
                    from engine.live.confirm_queue import upsert_from_trader

                    upsert_from_trader(self.trader)
                except Exception as _e:
                    EXCEPTION_LOG.record("pre_open.rs_fill_queue", _e)
                self._logger.info("[%s] RS slot fill (reduced risk): %s", self.symbol, why_sel)
            if not ok_sel:
                self._logger.info(
                    "[%s] DEFERRED by relative-BTC candidate selection: %s",
                    self.symbol,
                    why_sel,
                )
                self._record_open_signal(evt, "rejected", why_sel)
                self.trader.abort_open()
                return False
        except Exception as _e:
            EXCEPTION_LOG.record("pre_open.relative_btc_selection", _e)
            # Selection is preference, never a permission source. If its
            # research data is unavailable, preserve the already-authorized
            # legacy candidate and let the hard capacity gates decide.

        # 超限则轮换（同一 victim 互斥）；成功后原子预留坑位（防并发多开）
        for attempt in range(3):
            total = count_open(sw)
            same_dir = count_same_dir(sw, side_n)

            if total >= MAX_TOTAL or same_dir >= MAX_SAME_DIR:
                if not rotation_enabled():
                    why = (
                        f"MaxTotalPositions({total}>={MAX_TOTAL})"
                        if total >= MAX_TOTAL
                        else f"MaxSameDirectionPositions({side_n}={same_dir}>={MAX_SAME_DIR})"
                    )
                    self._logger.warning("[%s] BLOCKED: %s", self.symbol, why)
                    self._record_open_signal(evt, "rejected", why)
                    self.trader.abort_open()
                    return False

                metrics = collect_open_metrics(sw, exclude_symbol=symbol_upper)
                decision = decide_rotation(
                    metrics,
                    new_omega=new_omega,
                    new_tier=new_tier,
                    new_side=side_n,
                    max_total=MAX_TOTAL,
                    same_dir_cap=MAX_SAME_DIR,
                    force_same_dir=bool(same_dir >= MAX_SAME_DIR and total < MAX_TOTAL),
                )
                self._logger.info(
                    "[%s] ROTATION eval: total=%d same=%d new=%.1f decide=%s victim=%s(%s) reason=%s",
                    self.symbol, total, same_dir, decision.new_signal_score, decision.should_rotate,
                    decision.victim_symbol or "-", decision.victim_action or "-", decision.reason,
                )
                if not decision.should_rotate or not decision.victim_symbol:
                    why = (
                        f"MaxTotalPositions({total}>={MAX_TOTAL})"
                        if total >= MAX_TOTAL
                        else f"MaxSameDirectionPositions({side_n}={same_dir}>={MAX_SAME_DIR})"
                    )
                    self._record_open_signal(evt, "rejected", f"RotationDenied:{decision.reason}|{why}")
                    self.trader.abort_open()
                    return False

                victim = str(decision.victim_symbol).upper()
                if not mark_closing(victim):
                    self._logger.warning("[%s] ROTATION denied: %s already closing", self.symbol, victim)
                    self._record_open_signal(evt, "rejected", f"RotationBusy:{victim}")
                    self.trader.abort_open()
                    return False
                try:
                    self._record_open_signal(
                        evt, "cooldown",
                        f"RotationClose:{victim}:{decision.victim_action}:{decision.reason}",
                    )
                    self._logger.warning(
                        "[%s] ROTATION: closing %s action=%s for new signal (%s)",
                        self.symbol, victim, decision.victim_action, decision.reason,
                    )
                    closed = await self._close_position_by_symbol(
                        victim, reason=f"ROTATION_{decision.victim_action}", occupy_slot_until_flat=True
                    )
                    if not closed:
                        self._record_open_signal(evt, "rejected", f"RotationCloseFailed:{victim}")
                        self.trader.abort_open()
                        return False
                    try:
                        wait_s = float(os.environ.get("V5_ROTATION_WAIT_S", "6") or 6)
                    except Exception:
                        wait_s = 6.0
                    deadline = time.time() + max(1.5, wait_s)
                    flat = False
                    while time.time() < deadline:
                        if self.client:
                            try:
                                pos = await self.client.get_position(victim)
                                amt = float((pos or {}).get("positionAmt", 0) or 0) if isinstance(pos, dict) else 0.0
                                if abs(amt) <= 1e-12:
                                    flat = True
                                    break
                            except Exception:
                                pass
                        await asyncio.sleep(0.35)
                    if not flat:
                        self._logger.warning("[%s] ROTATION timeout: %s not flat on exchange", self.symbol, victim)
                        self._record_open_signal(evt, "rejected", f"RotationSlotTimeout:{victim}")
                        self.trader.abort_open()
                        return False
                    try:
                        st = getattr(sw, "_state", None)
                        if st is not None:
                            getattr(st, "exchange_positions", {}).pop(victim, None)
                            snap = (getattr(st, "agents", {}) or {}).get(victim)
                            if snap is not None:
                                snap.position_open = False
                        live_agents = getattr(sw, "_live_agents", None) or {}
                        vag = live_agents.get(victim)
                        if vag is not None:
                            vag.state.position_open = False
                            if getattr(getattr(vag, "trader", None), "_position", None) is not None:
                                vag.trader._position = None
                    except Exception:
                        pass
                finally:
                    clear_closing(victim)

            permit_same = MAX_SAME_DIR
            try:
                from engine.orthogonal.directional_guard import aligned_mr_max, event_is_aligned_mr
                if event_is_aligned_mr(evt):
                    permit_same = min(MAX_SAME_DIR, int(aligned_mr_max()))
            except Exception:
                permit_same = MAX_SAME_DIR
            ok, reason, total_now, same_now = await acquire_open_permit(
                sw, symbol=symbol_upper, side=side_n, max_total=MAX_TOTAL, max_same=permit_same,
            )
            if ok:
                self._logger.info(
                    "[%s] open permit OK reserved (total_before=%d same_before=%d cap=%d/%d)",
                    self.symbol, total_now, same_now, MAX_TOTAL, MAX_SAME_DIR,
                )
                from engine.live.protection_slots import reserve_protection_slot

                ok_p, why_p = reserve_protection_slot(symbol_upper, ttl_s=600.0)
                if not ok_p:
                    release_open_slot(symbol_upper)
                    self._logger.warning("[%s] BLOCKED protection reserve: %s", self.symbol, why_p)
                    self._record_open_signal(evt, "rejected", why_p)
                    self.trader.abort_open()
                    return False
                self._record_execution_event(
                    stage="permission",
                    event="PERMISSION_GRANTED",
                    reason="OK",
                    side=side_n,
                )
                self._record_execution_event(
                    stage="permission",
                    event="RESERVATION_CREATED",
                    reason="open_permit",
                    side=side_n,
                )
                self._record_execution_event(
                    stage="permission",
                    event="PROTECTION_RESERVED",
                    reason=why_p,
                    side=side_n,
                )
                self._reservation_event_logged = True
                break

            self._logger.info(
                "[%s] open permit denied (%s) total=%d same=%d attempt=%d — wait retry",
                self.symbol, reason, total_now, same_now, attempt,
            )
            if attempt >= 2:
                self._record_open_signal(evt, "rejected", reason)
                self.trader.abort_open()
                return False
            await asyncio.sleep(0.25)
        else:
            self._record_open_signal(evt, "rejected", "OpenPermitFailed")
            self.trader.abort_open()
            return False

        # Rule 3: 资金池
        try:
            from engine.global_risk_manager import calc_effective_margin_pool, open_budget_ratio

            bal_obj = getattr(sw, "_state", None)
            bal = getattr(bal_obj, "balance", None) if bal_obj else None
            total_balance = float(getattr(bal, "total_balance", 0) or 0) if bal else 0
            margin_used = float(getattr(bal, "margin_used", 0) or 0) if bal else 0
            upnl = float(getattr(bal, "unrealized_pnl", 0) or 0) if bal else 0
            if total_balance > 0:
                pool, base_pool, borrow_amt, port_roi, _ = calc_effective_margin_pool(
                    total_balance,
                    used_margin=margin_used,
                    unrealized_pnl=upnl,
                    wallet_ratio=open_budget_ratio(),
                )
                if margin_used >= pool:
                    release_open_slot(symbol_upper)
                    self._logger.warning(
                        "[%s] BLOCKED: margin pool exhausted. Used=%.2f >= Pool=%.2f "
                        "(base=%.2f + borrow=%.2f, wallet=%.2f, ROI=%.1f%%)",
                        self.symbol, margin_used, pool, base_pool, borrow_amt, total_balance, port_roi * 100.0,
                    )
                    self._record_open_signal(
                        evt,
                        "rejected",
                        f"MarginPoolExhausted(used={margin_used:.1f}>=pool={pool:.1f},borrow={borrow_amt:.1f})",
                    )
                    self.trader.abort_open()
                    return False
        except Exception as _e:
            EXCEPTION_LOG.record("pre_open.margin_pool_check", _e)

        facts["legacy_ok"] = True
        facts["legacy_why"] = "OK"
        return True

    async def _close_position_by_symbol(
        self,
        symbol: str,
        *,
        reason: str = "FORCE",
        occupy_slot_until_flat: bool = False,
    ) -> bool:
        """Force-close a symbol position on exchange; best-effort sync local agent state."""
        from engine.live.open_quality import mark_sl_cooldown
        from engine.live.position_caps import clear_closing, is_closing, mark_closing, normalize_side

        sym = str(symbol or "").upper().strip()
        if not sym:
            return False
        marked_here = False
        try:
            if occupy_slot_until_flat and not is_closing(sym):
                if not mark_closing(sym):
                    return False
                marked_here = True

            live_agents = getattr(self.state_writer, "_live_agents", None) if self.state_writer else None
            victim_agent = None
            if isinstance(live_agents, dict):
                for k, ag in live_agents.items():
                    if str(k or "").upper().strip() == sym:
                        victim_agent = ag
                        break

            if not self.client:
                self._logger.error("[%s] Cannot close %s: no exchange client", self.symbol, sym)
                return False

            # 平仓前快照（用于强制写 trade，避免漏账）
            entry_price = 0.0
            qty = 0.0
            side_label = ""
            upnl = 0.0
            open_coid = ""
            opened_at = 0.0
            try:
                pos_info = await self.client.get_position(sym)
                if isinstance(pos_info, dict):
                    amt = float(pos_info.get("positionAmt", 0) or 0.0)
                    qty = abs(amt)
                    if abs(amt) > 1e-12:
                        side_label = "LONG" if amt > 0 else "SHORT"
                    entry_price = float(pos_info.get("entryPrice", 0) or 0.0)
                    upnl = float(pos_info.get("unRealizedProfit", 0) or 0.0)
            except Exception as _e:
                EXCEPTION_LOG.record("close_by_symbol.pre_snapshot", _e)
            if victim_agent is not None:
                try:
                    open_coid = str(getattr(victim_agent, "_last_open_client_order_id", "") or "")
                    opened_at = float(getattr(victim_agent, "_last_open_fill_ts", 0.0) or 0.0)
                    if entry_price <= 0:
                        entry_price = float(getattr(victim_agent.state, "entry_price", 0.0) or 0.0)
                    if qty <= 0:
                        trp = getattr(getattr(victim_agent, "trader", None), "_position", None)
                        if trp is not None:
                            qty = abs(float(getattr(trp, "quantity", 0.0) or 0.0))
                            if not side_label:
                                side_label = normalize_side(getattr(getattr(trp, "side", None), "value", getattr(trp, "side", "")))
                except Exception:
                    pass

            self._logger.info("[%s] Force closing %s reason=%s qty=%.6f upnl=%.4f", self.symbol, sym, reason, qty, upnl)
            close_coid = f"V5C_{reason[:12]}_{sym}_{int(time.time()*1000)}"[:36]
            sent = await self._guarded_close(side=side_label, reason=str(reason), coid=close_coid, symbol=sym)
            if not sent.sent:
                self._logger.error(
                    "[%s] Force close %s not confirmed sent: %s %s", self.symbol, sym, sent.status, sent.why
                )
                return False
            side_label = sent.side or side_label
            close_order = sent.result
            close_ts = time.time()
            exit_price = 0.0
            try:
                exit_price = float(getattr(close_order, "avg_price", 0.0) or 0.0)
            except Exception:
                exit_price = 0.0
            if exit_price <= 0 and victim_agent is not None:
                try:
                    exit_price = float(getattr(victim_agent.state, "last_price", 0.0) or 0.0)
                except Exception:
                    exit_price = 0.0

            # 强制记账：轮换/强平也必须进 trades.jsonl
            try:
                if self.state_writer and qty > 0 and entry_price > 0:
                    from dashboard.state import TradeRecord

                    side_rec = "BUY" if side_label == "LONG" else "SELL"
                    if not side_label:
                        side_rec = "BUY"
                    outcome = "tp" if upnl >= 0 else "sl"
                    entry_om = 0.0
                    try:
                        if victim_agent is not None:
                            entry_om = float(getattr(victim_agent.state, "entry_omega", 0.0) or 0.0)
                    except Exception:
                        entry_om = 0.0
                    close_oid = int(getattr(close_order, "order_id", 0) or 0) if close_order is not None else 0
                    fee_usd = 0.0
                    try:
                        fee_usd = await _fee_usd_for_order(
                            self.client,
                            sym,
                            order_id=close_oid,
                            client_order_id=str(close_coid),
                        )
                    except Exception as _e_fee:
                        EXCEPTION_LOG.record("close_by_symbol.fee", _e_fee)
                        fee_usd = 0.0
                    trade = TradeRecord(
                        signal_id=str(close_coid),
                        position_lifecycle_id=str(open_coid or close_coid),
                        order_id=close_oid,
                        client_order_id=str(close_coid),
                        open_client_order_id=str(open_coid or ""),
                        close_client_order_id=str(close_coid),
                        open_fill_ts=float(opened_at or 0.0),
                        open_fill_price=float(entry_price),
                        open_fill_qty=float(qty),
                        close_fill_ts=float(close_ts),
                        close_fill_price=float(exit_price or entry_price),
                        close_fill_qty=float(qty),
                        symbol=sym,
                        side=side_rec,
                        entry_price=float(entry_price),
                        exit_price=float(exit_price or entry_price),
                        quantity=float(qty),
                        pnl_usd=float(upnl),
                        fee_usd=float(fee_usd or 0.0),
                        outcome=outcome,
                        opened_at=float(opened_at or max(0.0, close_ts - 60.0)),
                        closed_at=float(close_ts),
                        omega_at_entry=float(entry_om),
                        signal_type=f"V5_{reason[:24]}",
                        exit_reason_cn=str(reason),
                        invalid_for_parity=False,
                        invalid_reason="",
                    )
                    self.state_writer.record_trade(trade)
                    try:
                        self.state_writer.record_execution_event(
                            {
                                "ts": float(close_ts),
                                "stage": "fill",
                                "event": "ORDER_FILLED",
                                "symbol": sym,
                                "side": "SELL" if side_label == "LONG" else "BUY",
                                "reason": f"market_close:{reason}",
                                "client_order_id": str(close_coid),
                                "order_id": int(getattr(close_order, "order_id", 0) or 0) if close_order is not None else 0,
                                "position_lifecycle_id": str(open_coid or close_coid),
                                "fill_price": float(exit_price or entry_price),
                                "fill_qty": float(qty),
                            }
                        )
                    except Exception as _ee:
                        EXCEPTION_LOG.record("close_by_symbol.record_execution_event", _ee)
                    try:
                        self.state_writer.flush()
                    except Exception:
                        pass
                    if upnl < 0:
                        mark_sl_cooldown(sym, side=side_label, reason=reason)
            except Exception as _e:
                EXCEPTION_LOG.record("close_by_symbol.record_trade", _e)

            # 注意：occupy_slot_until_flat 时不要过早从 exchange_positions 删除，
            # 由调用方确认 flat 后再清，防止并发开仓吃到虚空位。
            if victim_agent is not None and not occupy_slot_until_flat:
                try:
                    victim_agent.state.position_open = False
                    victim_agent.state.unrealized_pnl = 0.0
                except Exception:
                    pass
                try:
                    tr = getattr(victim_agent, "trader", None)
                    if tr is not None and getattr(tr, "_position", None) is not None:
                        tr._position = None
                except Exception:
                    pass

            if not occupy_slot_until_flat:
                try:
                    st = getattr(self.state_writer, "_state", None) if self.state_writer else None
                    agents = getattr(st, "agents", {}) or {}
                    snap = agents.get(sym)
                    if snap is not None:
                        snap.position_open = False
                        snap.position_pnl = 0.0
                    getattr(st, "exchange_positions", {}).pop(sym, None)
                except Exception:
                    pass

            try:
                get_global_risk_manager().remove_position(sym)
            except Exception:
                pass

            return True
        except Exception as e:
            self._logger.error("[%s] _close_position_by_symbol(%s) failed: %s", self.symbol, sym, e)
            return False
        finally:
            if marked_here:
                clear_closing(sym)

    def _pre_open_direction_gate(
        self,
        evt: TradeEvent,
        *,
        evt_side: str,
        symbol_upper: str,
    ) -> tuple[bool, str, bool]:
        symbol_bias = str(getattr(self.trader, "get_symbol_bias", lambda: "FLAT")() or "FLAT").upper()
        very_strong_countertrend = False
        try:
            try:
                vsc = float(os.environ.get("V5_VERY_STRONG_COUNTERTREND_OMEGA", "4.5") or 4.5)
            except Exception:
                vsc = 4.5
            very_strong_countertrend = (
                float(getattr(evt, "omega", 0.0) or getattr(self.trader, "_cur_omega", 0.0) or 0.0) >= float(vsc)
                and symbol_bias in {"STRONG_BULLISH", "STRONG_BEARISH"}
            )
        except Exception:
            very_strong_countertrend = False
        return True, symbol_bias, very_strong_countertrend

    async def _phase_exchange_position_guard(self, evt: TradeEvent, *, evt_side: str) -> bool:
        """Phase 1: Check existing position on exchange, handle reverse close."""
        if not self.dry_run:
            try:
                from engine.live.exchange_position_guard import resolve_exchange_position_for_open

                existing_pos, pos_src = await resolve_exchange_position_for_open(
                    self.client,
                    symbol=self.symbol,
                    state_writer=self.state_writer,
                    log=self._logger,
                )
                if pos_src != "api":
                    self._logger.info("[%s] exchange position guard source=%s", self.symbol, pos_src)
                if existing_pos:
                    existing_amt = float(existing_pos.get("positionAmt", 0) or 0)
                    if abs(existing_amt) > 1e-12:
                        existing_side = "LONG" if existing_amt > 0 else "SHORT"
                        new_side = evt_side
                        if existing_side == new_side:
                            self._logger.warning(
                                "[%s] DUPLICATE_OPEN BLOCKED: Already %s (qty=%.6f) on exchange, skipping",
                                self.symbol, existing_side, abs(existing_amt),
                            )
                            self.state.position_open = True
                            self._record_open_signal(
                                evt,
                                "rejected",
                                f"InvalidInstruction:DuplicateOpen exchange already {existing_side} qty={abs(existing_amt):.6f}",
                            )
                            self.trader.abort_open()
                            return False
                        if existing_side != new_side:
                            close_side = "SELL" if existing_side == "LONG" else "BUY"
                            close_position_side = existing_side
                            close_qty = abs(existing_amt)
                            self._logger.warning(
                                "[%s] REVERSE_CLOSE: Closing %s (qty=%.6f) before opening %s",
                                self.symbol, existing_side, close_qty, new_side,
                            )
                            close_coid = ""
                            try:
                                close_coid = self._make_client_order_id("C")
                            except Exception:
                                close_coid = ""

                            async def _cancel_before_reverse() -> None:
                                await self._cancel_orders(context="REVERSE_CLOSE", scope="protective_only")

                            sent = await self._guarded_close(
                                side=existing_side,
                                reason=f"REVERSE_CLOSE:{new_side}",
                                coid=close_coid,
                                before_send=_cancel_before_reverse,
                            )
                            if sent.status in {"DEDUPED", "REFUSED"}:
                                self._logger.warning(
                                    "[%s] REVERSE_CLOSE not sent (%s), aborting new open", self.symbol, sent.why
                                )
                                self.state.position_open = True
                                self._record_open_signal(evt, "rejected", f"ReverseCloseDeduped:{sent.why}"[:200])
                                self.trader.abort_open()
                                return False
                            close_coid = sent.coid
                            close_order = sent.result
                            close_order = await self._reconcile_close_order_result(
                                close_order,
                                close_coid=close_coid,
                                position_side_label=str(existing_side),
                            )
                            if close_order and close_order.error:
                                self._logger.error(
                                    "[%s] REVERSE_CLOSE failed: %s, aborting new open",
                                    self.symbol, close_order.error,
                                )
                                self.state.position_open = True
                                self._record_open_signal(evt, "rejected", f"ReverseCloseFailed:{close_order.error}")
                                self.trader.abort_open()
                                return False
                            if close_order is None:
                                self._logger.warning(
                                    "[%s] REVERSE_CLOSE found no closeable exchange position after cancel_all, aborting new open for safety",
                                    self.symbol,
                                )
                                self.state.position_open = True
                                self._record_open_signal(evt, "rejected", "ReverseCloseNoPosition")
                                self.trader.abort_open()
                                return False
                            self._logger.info(
                                "[%s] REVERSE_CLOSE done: closed %s qty=%.6f, now opening %s",
                                self.symbol, existing_side, close_qty, new_side,
                            )
                            if self.state_writer:
                                entry_price = float(existing_pos.get("entryPrice", 0) or 0)
                                upnl = float(existing_pos.get("unRealizedProfit", 0) or 0)
                                from dashboard.state import TradeRecord
                                _open_coid = str(getattr(self, "_last_open_client_order_id", "") or "").strip()
                                _close_coid = str(getattr(close_order, "client_order_id", "") or close_coid or "").strip()
                                missing: list[str] = []
                                if not _open_coid:
                                    missing.append("open_client_order_id")
                                if not _close_coid:
                                    missing.append("close_client_order_id")
                                if float(entry_price or 0.0) <= 0 or float(close_qty or 0.0) <= 0:
                                    missing.append("open_fill")
                                if float(close_qty or 0.0) <= 0:
                                    missing.append("close_fill")
                                trade = TradeRecord(
                                    signal_id=_close_coid or f"reverse_{self.symbol}_{int(time.time() * 1000)}",
                                    position_lifecycle_id=str(_open_coid or ""),
                                    order_id=int(getattr(close_order, "order_id", 0) or 0),
                                    client_order_id=_close_coid,
                                    open_client_order_id=str(_open_coid or ""),
                                    close_client_order_id=_close_coid,
                                    close_fill_ts=time.time(),
                                    close_fill_price=float(self.state.last_price or evt.entry_price),
                                    close_fill_qty=float(close_qty or 0.0),
                                    symbol=self.symbol,
                                    side="BUY" if existing_side == "LONG" else "SELL",
                                    entry_price=entry_price,
                                    exit_price=float(self.state.last_price or evt.entry_price),
                                    quantity=close_qty,
                                    pnl_usd=upnl,
                                    outcome="tp" if upnl >= 0 else "sl",
                                    opened_at=time.time() - 3600,
                                    closed_at=time.time(),
                                    omega_at_entry=0.0,
                                    signal_type="V5_REVERSE",
                                    invalid_for_parity=bool(missing),
                                    invalid_reason=_compose_parity_invalid_reason("reverse_close", missing),
                                )
                                self.state_writer.record_trade(trade)
                                self.state_writer.flush()
            except Exception as e:
                self._logger.error(
                    "[%s] ABORTING OPEN: Failed to check existing position: %s. Cannot safely open without knowing exchange state.",
                    self.symbol, e,
                )
                try:
                    from engine.live.position_caps import mark_positions_unknown

                    mark_positions_unknown(f"open_guard:{type(e).__name__}", state_writer=self.state_writer)
                except Exception:
                    pass
                self._record_open_signal(evt, "rejected", f"POSITIONS_UNKNOWN:{e}")
                self.trader.abort_open()
                return False
        return True

    def _cached_open_wallet(self) -> tuple[float, float]:
        """Last heartbeat wallet and its age in seconds."""
        try:
            bal = getattr(getattr(self.state_writer, "_state", None), "balance", None)
            avail = float(getattr(bal, "available_balance", 0.0) or 0.0)
            total = float(getattr(bal, "total_balance", 0.0) or 0.0)
            ts = float(getattr(bal, "timestamp", 0.0) or 0.0)
            age = (time.time() - ts) if ts > 0 else 1e9
            wallet = avail if avail > 0.0 else total
            return float(wallet or 0.0), float(age)
        except Exception:
            return 0.0, 1e9

    def _cached_symbol_leverage(self) -> int:
        try:
            st = getattr(self.state_writer, "_state", None)
            ep = (getattr(st, "exchange_positions", {}) or {}).get(self.symbol)
            if ep is None:
                return 0
            return int(float(getattr(ep, "leverage", 0) or 0))
        except Exception:
            return 0

    async def _phase_grm_sizing(self, evt: TradeEvent) -> dict | None:
        """Phase 2: execution-side preflight only; strategy owns sizing decisions."""
        from engine.live.exec_submit import (
            format_open_rest_error,
            prefer_cached_open_wallet,
            resolve_open_wallet,
        )

        try:
            tmo = float(os.environ.get("V5_OPEN_BALANCE_TIMEOUT_S", "8") or 8)
        except Exception:
            tmo = 8.0
        try:
            retries = int(float(os.environ.get("V5_OPEN_BALANCE_RETRIES", "3") or 3))
        except Exception:
            retries = 3
        try:
            retry_s = float(os.environ.get("V5_OPEN_BALANCE_RETRY_S", "0.4") or 0.4)
        except Exception:
            retry_s = 0.4
        try:
            cache_max_age = float(os.environ.get("V5_OPEN_BALANCE_CACHE_MAX_AGE_S", "90") or 90)
        except Exception:
            cache_max_age = 90.0
        try:
            prefer_age = float(os.environ.get("V5_OPEN_BALANCE_PREFER_CACHE_AGE_S", "45") or 45)
        except Exception:
            prefer_age = 45.0
        retries = max(1, retries)
        last_err: Exception | None = None
        live_ok = False
        balance: float | None = None
        src = ""
        cached, cache_age = self._cached_open_wallet()
        if prefer_cached_open_wallet(
            cached_wallet=cached,
            cache_age_s=cache_age,
            prefer_max_age_s=prefer_age,
        ):
            balance, src = resolve_open_wallet(
                live=None,
                live_ok=False,
                cached_wallet=cached,
                cache_age_s=cache_age,
                cache_max_age_s=cache_max_age,
            )
            self._logger.info(
                "[%s] BALANCE_CACHE_FIRST: heartbeat wallet=%.4f age=%.1fs — skip REST",
                self.symbol,
                float(balance or 0.0),
                float(cache_age),
            )
        else:
            for attempt in range(retries):
                try:
                    balance = await asyncio.wait_for(self.client.get_usdt_balance(), timeout=max(2.0, tmo))
                    live_ok = True
                    break
                except Exception as e:
                    last_err = e
                    self._logger.warning(
                        "[%s] get_usdt_balance attempt %d/%d failed: %s",
                        self.symbol,
                        attempt + 1,
                        retries,
                        format_open_rest_error(e),
                    )
                    if attempt + 1 < retries:
                        await asyncio.sleep(max(0.05, retry_s))
            balance, src = resolve_open_wallet(
                live=balance,
                live_ok=live_ok,
                cached_wallet=cached,
                cache_age_s=cache_age,
                cache_max_age_s=cache_max_age,
            )
        if balance is None:
            why = "wallet=0" if src == "wallet=0" else (format_open_rest_error(last_err) if last_err else src)
            self._logger.error("[%s] BALANCE_UNKNOWN: get_usdt_balance failed: %s", self.symbol, last_err or why)
            self._record_open_signal(evt, "rejected", f"BALANCE_UNKNOWN:{why}")
            self._record_execution_event(
                stage="pre_rest",
                event="OPEN_FAIL",
                reason=f"BALANCE_UNKNOWN:{last_err or why}",
                side=str(getattr(evt, "side", "") or ""),
                client_order_id=str(getattr(self, "_last_open_client_order_id", "") or ""),
            )
            try:
                from engine.live.confirm_queue import release_unsubmitted_claim
                release_unsubmitted_claim(
                    str(getattr(self.trader, "_pending_signal_id", "") or ""),
                    reason=f"BALANCE_UNKNOWN:{why}",
                )
            except Exception as _e:
                EXCEPTION_LOG.record("main.release_unsubmitted_balance", _e)
            self.trader.abort_open()
            return None
        if src == "cache" and last_err is not None:
            self._logger.warning(
                "[%s] BALANCE_CACHE: using heartbeat wallet=%.4f age=%.1fs after REST fail: %s",
                self.symbol,
                float(balance),
                float(cache_age),
                format_open_rest_error(last_err),
            )
        try:
            balance = float(balance or 0.0)
        except (TypeError, ValueError):
            balance = 0.0
        if balance <= 0.0:
            self._logger.error("[%s] BALANCE_UNKNOWN: wallet=0.0 (not opening)", self.symbol)
            self._record_open_signal(evt, "rejected", "BALANCE_UNKNOWN:wallet=0")
            self._record_execution_event(
                stage="pre_rest",
                event="OPEN_FAIL",
                reason="BALANCE_UNKNOWN:wallet=0",
                side=str(getattr(evt, "side", "") or ""),
                client_order_id=str(getattr(self, "_last_open_client_order_id", "") or ""),
            )
            self.trader.abort_open()
            return None

        entry_price = float(evt.entry_price or 0.0)
        if entry_price <= 0:
            self._logger.error("[%s] Invalid entry_price=%.8f, not opening", self.symbol, entry_price)
            self._record_open_signal(evt, "rejected", f"InvalidEntryPrice:{entry_price}")
            self.trader.abort_open()
            return None

        stop_loss = float(evt.stop_loss or 0.0)
        stop_distance = abs(entry_price - stop_loss)
        if stop_distance < 1e-12:
            self._logger.error("[%s] Stop distance too small, not opening", self.symbol)
            self._record_open_signal(evt, "rejected", f"StopDistanceTooSmall:{stop_distance}")
            self.trader.abort_open()
            return None

        return {
            "balance": balance,
            "entry_price": entry_price,
            "stop_loss": stop_loss,
            "stop_distance": stop_distance,
            "grm_enabled": False,
            "grm_notional": 0.0,
            "grm_leverage": 0,
            "risk": None,
        }

    def _abort_if_leverage_below_min(self, evt: TradeEvent, evt_side: str, *, where: str) -> bool:
        """True = aborted. Skip open below V5_OPEN_MIN_LEVERAGE; never bump."""
        ok, why = leverage_meets_open_min(int(self.leverage or 0))
        if ok:
            return False
        self._logger.warning(
            "[%s] BLOCKED %s: %s — skip open (do not bump leverage)",
            self.symbol,
            where,
            why,
        )
        self.state.position_open = False
        self._record_open_signal(evt, "rejected", why)
        self._record_execution_event(
            stage="pre_rest",
            event="OPEN_FAIL",
            reason=why,
            side=evt_side,
            client_order_id=str(getattr(self, "_last_open_client_order_id", "") or ""),
        )
        self.trader.abort_open()
        return True

    async def _phase_open_sizing_and_preflight(self, evt: TradeEvent, *, evt_side: str) -> dict | None:
        self._risk_key = ""
        sizing = await self._phase_grm_sizing(evt)
        if sizing is None:
            return None
        balance = float(sizing.get("balance") or 0.0)
        entry_price = float(sizing.get("entry_price") or 0.0)
        stop_loss = float(sizing.get("stop_loss") or 0.0)
        stop_distance = float(sizing.get("stop_distance") or 0.0)
        explicit_leverage = int(float(getattr(evt, "target_leverage", 0) or 0) or 0)
        evt_tier = str(getattr(evt, "signal_tier", "") or getattr(self.trader, "signal_tier", "") or "")
        try:
            from engine.live.open_quality import coerce_omega
            open_omega = coerce_omega(getattr(evt, "omega", None))
            if not math.isfinite(open_omega):
                open_omega = coerce_omega(getattr(self.trader, "_cur_omega", None))
        except Exception:
            open_omega = float("nan")
        tier = resolve_signal_tier(open_omega, explicit=evt_tier)
        target_leverage = resolve_open_leverage(
            tier,
            omega=open_omega,
            fallback=int(getattr(self, "_configured_leverage", 0) or self.leverage or DEFAULT_LEVERAGE),
            explicit=explicit_leverage,
        )

        # SPES v6 Capital Layer: Opportunity Score → dynamic leverage (+ margin sizing when enforce).
        opp_decision = None
        capital_enforce = False
        capital_margin_size = False
        try:
            from engine.capital_opportunity import (
                append_shadow as _cap_shadow,
                compute_opportunity,
                enforce_enabled as _cap_enforce,
                shadow_enabled as _cap_shadow_on,
                use_margin_topology_sizing as _cap_margin_size,
            )
            from engine.breadth_manager import BreadthManager
            from engine.regime_router import decision_from_trader

            capital_enforce = bool(_cap_enforce())
            btc_bias0 = str(BTCDirectionManager.get_trend_bias() or "FLAT")
            try:
                br = float(BreadthManager.get_instance().get_up_ratio() or 0.0)
            except Exception:
                br = 0.0
            try:
                d0 = decision_from_trader(
                    self.trader,
                    symbol=str(self.symbol or ""),
                    price=float(entry_price or 0.0),
                    btc_bias=btc_bias0,
                )
                reg0 = str(getattr(d0, "regime", "") or "") if d0 is not None else ""
            except Exception:
                reg0 = ""
            bias0 = ""
            try:
                from engine.orthogonal.runtime import last_portfolio_decision
                pd0 = last_portfolio_decision()
                if pd0 is not None:
                    bias0 = str(getattr(pd0, "directional_bias", "") or "")
                    if not reg0:
                        reg0 = str(getattr(pd0, "portfolio_regime", "") or "")
            except Exception:
                bias0 = ""
            src0 = str(getattr(evt, "engine_source", "") or "").upper().strip()
            vol0 = float(getattr(self.trader, "_cur_vol_ratio", 1.0) or 1.0)
            if vol0 != vol0:
                vol0 = 1.0
            opp_decision = compute_opportunity(
                regime=reg0,
                engine_source=src0,
                side=str(evt_side or ""),
                btc_bias=btc_bias0,
                breadth_up_ratio=br,
                vol_ratio=vol0,
                btc_state=BTCDirectionManager.get_instance(),
                update_streak=True,
                directional_bias=bias0,
            )
            capital_margin_size = bool(
                capital_enforce
                and _cap_margin_size(engine_source=src0, band=str(opp_decision.band or ""))
            )
            if _cap_shadow_on() or capital_enforce:
                try:
                    state_dir = Path(getattr(self.state_writer, "_dir", DASHBOARD_STATE_DIR))
                    _cap_shadow(
                        state_dir,
                        opp_decision,
                        extra={
                            "symbol": str(self.symbol or ""),
                            "side": str(evt_side or ""),
                            "tier_fallback": tier,
                            "tier_leverage": int(target_leverage),
                            "wallet": float(balance or 0.0),
                            "margin_sizing": bool(capital_margin_size),
                        },
                        force=bool(capital_enforce),
                    )
                except Exception as _e:
                    EXCEPTION_LOG.record("capital_layer.shadow", _e)
            if capital_enforce and int(explicit_leverage or 0) <= 0:
                target_leverage = int(opp_decision.target_leverage)
                self._logger.info(
                    "[%s] CapitalLayer leverage: score=%.1f band=%s target=%dx (was tier=%s) margin_sizing=%s",
                    self.symbol,
                    float(opp_decision.score),
                    opp_decision.band,
                    target_leverage,
                    tier,
                    capital_margin_size,
                )
        except Exception as _e:
            EXCEPTION_LOG.record("capital_layer.opportunity", _e)

        self.leverage = int(target_leverage)
        try:
            src_lev = str(getattr(evt, "engine_source", "") or "").upper().strip()
            if src_lev == "TREND":
                from engine.capital_opportunity import p0_trend_leverage_cap
                tcap = int(p0_trend_leverage_cap() or 0)
                if tcap > 0 and int(self.leverage) > int(tcap):
                    self._logger.info(
                        "[%s] P0 TREND lev cap: %dx -> %dx (explicit=%s)",
                        self.symbol, self.leverage, tcap, explicit_leverage or "-",
                    )
                    self.leverage = int(tcap)
        except Exception as _e:
            EXCEPTION_LOG.record("capital_layer.p0_trend_lev_cap", _e)
        self._logger.info(
            "[%s] Dynamic leverage: tier=%s target=%dx (omega=%s explicit=%s)",
            self.symbol,
            tier,
            self.leverage,
            f"{open_omega:.3f}" if math.isfinite(open_omega) else "nan",
            explicit_leverage or "-",
        )

        # 杠杆安全自适应: 优先用真实止损距离；否则回退 atr_sl×ATR
        try:
            _entry = float(entry_price or 0.0)
            _sd = float(stop_distance or 0.0)
            if capital_enforce and _entry > 0 and _sd > 0:
                from engine.capital_opportunity import safe_leverage_for_stop as _safe_lev
                from engine.live.helpers import open_min_leverage as _open_min_lev
                _safe = _safe_lev(entry=_entry, stop_distance=_sd, target=int(self.leverage))
                _mn = int(_open_min_lev() or 0)
                if _safe < self.leverage:
                    if _mn > 0 and _safe < _mn <= int(self.leverage):
                        self._logger.info(
                            "[%s] CapitalLayer lev safety kept %dx (would be %dx < min %dx)",
                            self.symbol, self.leverage, _safe, _mn,
                        )
                    else:
                        self._logger.info(
                            "[%s] CapitalLayer lev safety: %dx -> %dx (stop_pct=%.4f%%)",
                            self.symbol, self.leverage, _safe, (_sd / _entry) * 100.0,
                        )
                        self.leverage = int(_safe)
            else:
                _atr = float(getattr(evt, "atr_value", 0.0) or 0.0)
                _atr_sl = float(getattr(self.trader, "atr_sl", 22.0) or 22.0)
                if _atr > 0 and _entry > 0 and _atr_sl > 0:
                    _stop_pct = _atr_sl * _atr / _entry
                    if _stop_pct > 0:
                        _safe_lev = int(0.6 / _stop_pct)
                        _safe_lev = max(1, min(_safe_lev, self.leverage))
                        try:
                            from engine.live.helpers import open_min_leverage as _open_min_lev
                            _mn = int(_open_min_lev() or 0)
                        except Exception:
                            _mn = 0
                        if _safe_lev < self.leverage:
                            if _mn > 0 and _safe_lev < _mn <= int(self.leverage):
                                self._logger.info(
                                    "[%s] Leverage safety kept %dx (would be %dx < min %dx)",
                                    self.symbol, self.leverage, _safe_lev, _mn,
                                )
                            else:
                                self._logger.info(
                                    "[%s] Leverage safety: %dx -> %dx (atr_sl=%.0f atr=%.4f stop_pct=%.4f%%)",
                                    self.symbol, self.leverage, _safe_lev, _atr_sl, _atr, _stop_pct * 100
                                )
                                self.leverage = _safe_lev
        except Exception:
            pass

        if self._abort_if_leverage_below_min(evt, evt_side, where="pre_set_leverage"):
            return None

        try:
            tmo_lev = float(os.environ.get("V5_OPEN_LEVERAGE_TIMEOUT_S", "8") or 8)
        except Exception:
            tmo_lev = 8.0
        try:
            lev_retries = int(float(os.environ.get("V5_OPEN_LEVERAGE_RETRIES", "3") or 3))
        except Exception:
            lev_retries = 3
        try:
            lev_retry_s = float(os.environ.get("V5_OPEN_LEVERAGE_RETRY_S", "0.4") or 0.4)
        except Exception:
            lev_retry_s = 0.4
        from engine.live.exec_submit import apply_open_leverage
        lev_cap = 0
        try:
            src_lev = str(getattr(evt, "engine_source", "") or "").upper().strip()
            mode_lev = str(getattr(evt, "entry_mode", "") or "").upper().strip()
            if src_lev in {"TREND", "FAST_PROBE"} or mode_lev == "FAST_PROBE":
                from engine.capital_opportunity import p0_trend_leverage_cap
                lev_cap = int(p0_trend_leverage_cap() or 0)
        except Exception:
            lev_cap = 0
        lev_chain: dict[str, int | str] = {}
        lev_ok, lev_src = await apply_open_leverage(
            self.client.set_leverage,
            symbol=self.symbol,
            target=int(self.leverage),
            timeout_s=tmo_lev,
            retries=lev_retries,
            retry_s=lev_retry_s,
            cached_leverage=self._cached_symbol_leverage(),
            cap=int(lev_cap or 0),
            result=lev_chain,
        )
        if lev_ok:
            try:
                actual_lev = int(lev_chain.get("actual") or self.leverage or 0)
            except (TypeError, ValueError):
                actual_lev = int(self.leverage or 0)
            if actual_lev > 0:
                self.leverage = actual_lev
            self.trader.set_actual_leverage(self.leverage)
            self._logger.info("[%s] Leverage set to %dx (%s)", self.symbol, self.leverage, lev_src)
            try:
                self._record_execution_event(
                    stage="pre_rest",
                    event="LEVERAGE_CHAIN",
                    reason=(
                        f"planned={lev_chain.get('planned') or self.leverage}"
                        f"|actual={self.leverage}|cap={lev_cap}|src={lev_src}"
                    ),
                    side=evt_side,
                    client_order_id=str(getattr(self, "_last_open_client_order_id", "") or ""),
                    payload={
                        "planned": int(lev_chain.get("planned") or 0),
                        "actual": int(self.leverage or 0),
                        "cap": int(lev_cap or 0),
                        "source": str(lev_src or ""),
                    },
                )
            except Exception:
                pass
        else:
            why = lev_src or "unknown"
            self._logger.error(
                "[%s] set_leverage FAILED: %s, ABORTING order to prevent wrong leverage!",
                self.symbol,
                why,
            )
            self.state.position_open = False
            self._record_open_signal(evt, "rejected", f"SetLeverageFailed:{why}")
            self._record_execution_event(
                stage="pre_rest",
                event="OPEN_FAIL",
                reason=f"SET_LEVERAGE_FAILED:{why}",
                side=evt_side,
                client_order_id=str(getattr(self, "_last_open_client_order_id", "") or ""),
            )
            self.trader.abort_open()
            return None

        try:
            side_enum = evt.side if isinstance(getattr(evt, "side", None), Side) else None
            if side_enum is None:
                s0 = str(getattr(evt, "side", "") or "").upper()
                side_enum = Side.LONG if s0 in {"LONG", "BUY"} else Side.SHORT
            sl0, _, _, _ = self.trader.calibrate_stop_loss(
                float(entry_price),
                side_enum,
                float(stop_loss),
                leverage=float(self.leverage),
            )
            if abs(float(sl0) - float(stop_loss)) > max(1e-8, abs(float(stop_loss)) * 1e-8):
                stop_loss = float(sl0)
                evt.stop_loss = float(round(float(sl0), 8))
                evt.risk_distance = float(round(abs(float(entry_price) - float(sl0)), 8))
                try:
                    p0 = getattr(self.trader, "_position", None)
                    if p0 is not None:
                        p0.stop_loss = float(evt.stop_loss)
                        if not bool(getattr(p0, "confirmed", True)):
                            p0.initial_stop_loss = float(evt.stop_loss)
                        p0.risk_distance = float(max(abs(float(entry_price) - float(evt.stop_loss)), 1e-8))
                except Exception as _e:
                    EXCEPTION_LOG.record("_handle_open.sync_trader_position_stop", _e)
            stop_distance = abs(float(entry_price) - float(stop_loss))
            if stop_distance < 1e-12:
                self._logger.error("[%s] Stop distance too small after leverage calibration, not opening", self.symbol)
                self._record_open_signal(evt, "rejected", f"StopDistanceTooSmallAfterCalibrate:{stop_distance}")
                self.trader.abort_open()
                return None
            # Re-apply stop-distance safety after calibrate (enforce path).
            if capital_enforce and entry_price > 0 and stop_distance > 0:
                try:
                    from engine.capital_opportunity import safe_leverage_for_stop as _safe_lev2
                    _s2 = _safe_lev2(entry=float(entry_price), stop_distance=float(stop_distance), target=int(self.leverage))
                    if _s2 < int(self.leverage):
                        self._logger.info(
                            "[%s] CapitalLayer post-calibrate lev: %dx -> %dx",
                            self.symbol, self.leverage, _s2,
                        )
                        self.leverage = int(_s2)
                        await self.client.set_leverage(self.symbol, self.leverage)
                        self.trader.set_actual_leverage(self.leverage)
                except Exception as _e:
                    EXCEPTION_LOG.record("capital_layer.post_calibrate_lev", _e)
        except Exception as _e:
            EXCEPTION_LOG.record("_handle_open.calibrate_stop", _e)

        if self._abort_if_leverage_below_min(evt, evt_side, where="post_calibrate"):
            return None

        strategy_risk_pct = float(getattr(evt, "position_risk_pct", 0.0) or 0.0)
        risk_budget_usd = 0.0
        wallet_risk_base = float(balance or 0.0)
        try:
            bal_st = getattr(getattr(self.state_writer, "_state", None), "balance", None)
            state_wallet = float(getattr(bal_st, "total_balance", 0.0) or 0.0)
            if state_wallet > 0:
                wallet_risk_base = state_wallet
        except Exception:
            pass
        capital_notional: float | None = None
        capital_error = ""
        if capital_enforce:
            if opp_decision is None:
                capital_error = "opportunity_unavailable"
            elif not (balance > 0 and entry_price > 0):
                capital_error = "balance_or_entry_unavailable"
            else:
                try:
                    from engine.capital_opportunity import (
                        apply_slot_quality_scale as _slot_q,
                        notional_from_margin_leverage as _ntl,
                    )
                    wallet_total = float(wallet_risk_base)
                    margin_used = 0.0
                    try:
                        bal_st = getattr(getattr(self.state_writer, "_state", None), "balance", None)
                        if bal_st is not None:
                            wt = float(getattr(bal_st, "total_balance", 0.0) or 0.0)
                            if wt > 0:
                                wallet_total = wt
                            margin_used = float(getattr(bal_st, "margin_used", 0.0) or 0.0)
                    except Exception:
                        pass
                    capital_notional = float(
                        _ntl(
                            float(wallet_total),
                            int(self.leverage),
                            decision=opp_decision,
                            available_usd=float(balance),
                            margin_used_usd=float(margin_used),
                        )
                    )
                    try:
                        from engine.global_risk_manager import get_global_risk_manager
                        _conf_mult = float(get_global_risk_manager().get_symbol_confidence_mult(self.symbol) or 1.0)
                        _before = float(capital_notional)
                        capital_notional = float(
                            _slot_q(
                                capital_notional,
                                int(self.leverage),
                                _conf_mult,
                                wallet_usd=float(wallet_total),
                                decision=opp_decision,
                                available_usd=float(balance),
                                margin_used_usd=float(margin_used),
                            )
                        )
                        if abs(float(capital_notional) - _before) > 1e-6:
                            self._logger.info(
                                "[%s] CapitalLayer slot scale: conf=%.2f notional $%.2f -> $%.2f",
                                self.symbol, _conf_mult, _before, capital_notional,
                            )
                    except Exception:
                        pass
                    if float(capital_notional or 0.0) <= 0:
                        capital_error = "no_active_margin"
                        capital_notional = 0.0
                    else:
                        src_size = str(getattr(evt, "engine_source", "") or "MR").upper().strip()
                        if src_size != "TREND":
                            from engine.live.mr_cluster import cap_notional_to_mr_risk

                            # Full unit here. The open-source discount is the final cap below.
                            uncapped_notional = float(capital_notional)
                            capital_notional = cap_notional_to_mr_risk(
                                uncapped_notional,
                                entry=float(entry_price),
                                stop=float(getattr(evt, "stop_loss", 0.0) or stop_loss),
                                wallet=float(wallet_total),
                                risk_mult=1.0,
                                leverage=int(self.leverage or 0),
                                decision=opp_decision,
                            )
                            if capital_notional + 1e-9 < uncapped_notional:
                                self._logger.info(
                                    "[%s] MR stop-risk cap: notional $%.2f -> $%.2f mult=%.2f",
                                    self.symbol,
                                    uncapped_notional,
                                    capital_notional,
                                    1.0,
                                )
                        self._logger.info(
                            "[%s] CapitalLayer sizing: score=%.1f band=%s margin_pct=%.2f%% lev=%dx "
                            "wallet=$%.2f avail=$%.2f notional=$%.2f",
                            self.symbol,
                            float(opp_decision.score),
                            opp_decision.band,
                            float(opp_decision.margin_pct_wallet) * 100.0,
                            int(self.leverage),
                            wallet_total,
                            float(balance),
                            float(capital_notional),
                        )
                except Exception as _e:
                    EXCEPTION_LOG.record("capital_layer.sizing", _e)
                    capital_error = f"CapitalLayerSizingFailed:{_e}"
                    capital_notional = None
        from engine.live.sizing_gate import resolve_open_sizing
        sized = resolve_open_sizing(
            evt,
            entry_price=float(entry_price),
            stop_distance=float(stop_distance),
            balance=float(balance),
            capital_notional=capital_notional,
            capital_error=capital_error,
            capital_enforce=bool(capital_enforce),
        )
        if not sized.ok:
            self._logger.error("[%s] sizing rejected: %s", self.symbol, sized.reason)
            self._record_open_signal(evt, "rejected", str(sized.reason or "SizingRejected"))
            self.trader.abort_open()
            return None
        quantity = float(sized.quantity)
        notional = float(sized.notional)
        risk_budget_usd = float(stop_distance) * float(quantity)
        if sized.risk_pct > 0:
            strategy_risk_pct = float(sized.risk_pct)
        elif float(wallet_total := float(balance or 0.0)) > 0:
            strategy_risk_pct = (risk_budget_usd / wallet_total) if wallet_total > 0 else 0.0

        # Final live sizing invariant: topology and leverage may allocate margin,
        # but neither may raise stop-loss dollars above the configured risk cap.
        from engine.live.helpers import live_position_risk_pct

        live_risk_pct = float(live_position_risk_pct(strategy_risk_pct))
        from engine.live.portfolio_risk_budget import (
            compute_headroom,
            headroom_gates_size,
            is_trend_class,
            max_qty_for_risk,
            planned_risk_usd,
            trend_risk_pct,
        )

        trend_class = is_trend_class(getattr(evt, "engine_source", ""), getattr(evt, "entry_mode", ""))
        if trend_class and trend_risk_pct() > 0:
            live_risk_pct = min(live_risk_pct, trend_risk_pct()) if live_risk_pct > 0 else trend_risk_pct()
        from engine.orthogonal.directional_guard import apply_open_risk_once

        configured_pct = float(live_position_risk_pct(0.0))
        if trend_class and trend_risk_pct() > 0:
            trend_pct = float(trend_risk_pct())
            configured_pct = min(configured_pct, trend_pct) if configured_pct > 0 else trend_pct
        if configured_pct <= 0:
            configured_pct = float(live_risk_pct)
        hard_stop_risk_cap = apply_open_risk_once(wallet_risk_base * configured_pct, evt)
        if hard_stop_risk_cap <= 0:
            self._logger.error("[%s] stop-risk cap unavailable; refusing open", self.symbol)
            self._record_open_signal(evt, "rejected", "StopRiskCapUnavailable")
            self.trader.abort_open()
            return None
        budget_state_dir = Path(getattr(self.state_writer, "_dir", DASHBOARD_STATE_DIR))
        budget_view = compute_headroom(self.state_writer, budget_state_dir)
        budget_block = budget_view.block_reason()
        if budget_block:
            self._logger.error("[%s] risk budget refuses open: %s", self.symbol, budget_block)
            self._record_open_signal(evt, "rejected", budget_block)
            self.trader.abort_open()
            return None
        allowed_risk = hard_stop_risk_cap
        if headroom_gates_size():
            allowed_risk = min(allowed_risk, budget_view.headroom)
        if allowed_risk <= 0:
            self._logger.warning("[%s] BLOCKED portfolio headroom: %s", self.symbol, budget_view.summary())
            self._record_open_signal(evt, "rejected", f"PortfolioHeadroom({budget_view.summary()})")
            self.trader.abort_open()
            return None
        sl_for_risk = float(getattr(evt, "stop_loss", 0.0) or stop_loss)
        max_qty = max_qty_for_risk(float(entry_price), sl_for_risk, allowed_risk)
        if quantity > max_qty:
            quantity = max_qty
            notional = quantity * float(entry_price)
            self._logger.warning(
                "[%s] Risk budget clamp: cap=$%.4f headroom=$%.4f qty=%.8f notional=$%.2f",
                self.symbol,
                hard_stop_risk_cap,
                budget_view.headroom,
                quantity,
                notional,
            )
        risk_budget_usd = planned_risk_usd(float(entry_price), sl_for_risk, quantity)
        if wallet_risk_base > 0:
            strategy_risk_pct = risk_budget_usd / wallet_risk_base

        risk_per_unit = risk_budget_usd
        self._logger.info(
            "[%s] Position sizing: risk_budget=$%.2f (risk_pct=%.4f bal=$%.2f), notional=$%.2f, qty=%.8f, risk_if_stopped=$%.2f mode=%s",
            self.symbol,
            risk_budget_usd,
            strategy_risk_pct,
            float(balance or 0.0),
            notional,
            quantity,
            risk_per_unit,
            sized.mode,
        )

        try:
            exchange_info = await self.client.get_exchange_info(self.symbol)
            if exchange_info:
                step_size = 0.0
                min_qty = 0.0
                min_notional = 0.0
                for filter in exchange_info.get("filters", []):
                    if not isinstance(filter, dict):
                        continue
                    if filter.get("filterType") == "LOT_SIZE":
                        step_size = float(filter.get("stepSize", 0.0) or 0.0)
                        min_qty = float(filter.get("minQty", 0.0) or 0.0)
                    elif filter.get("filterType") == "MIN_NOTIONAL":
                        min_notional = float(filter.get("notional", filter.get("minNotional", 0.0)) or 0.0)

                if step_size > 0:
                    quantity = math.floor(quantity / step_size + 1e-9) * step_size
                below_min = ""
                if min_qty > 0 and quantity + 1e-12 < min_qty:
                    below_min = f"BelowMinQty:{quantity:.8f}<{min_qty:.8f}"
                elif min_notional > 0 and quantity * entry_price + 1e-12 < min_notional:
                    below_min = f"BelowMinNotional:{quantity * entry_price:.4f}<{min_notional:.4f}"
                if below_min:
                    self._logger.warning("[%s] risk-sized qty under exchange minimum: %s", self.symbol, below_min)
                    self._record_open_signal(evt, "rejected", below_min)
                    self.trader.abort_open()
                    return None

                self._logger.info(
                    "[%s] Quantity after filters: %.8f (minQty=%.8f step=%.8f minNotional=%.2f)",
                    self.symbol,
                    quantity,
                    min_qty,
                    step_size,
                    min_notional,
                )
        except Exception as e:
            self._logger.warning("[%s] Failed to get exchange info for precision adjustment: %s", self.symbol, e)

        if quantity <= 0:
            self._logger.error("[%s] Quantity is zero or negative, not opening", self.symbol)
            self._record_open_signal(evt, "rejected", f"QuantityInvalid:{quantity}")
            self.trader.abort_open()
            return None

        final_stop_risk = planned_risk_usd(float(entry_price), sl_for_risk, float(quantity))
        if final_stop_risk > allowed_risk + max(1e-6, allowed_risk * 1e-6):
            self._logger.error(
                "[%s] Rounded qty exceeds risk budget: risk=$%.4f allowed=$%.4f",
                self.symbol,
                final_stop_risk,
                allowed_risk,
            )
            self._record_open_signal(
                evt,
                "rejected",
                f"StopRiskCapExceeded:{final_stop_risk:.4f}>{allowed_risk:.4f}",
            )
            self.trader.abort_open()
            return None
        notional = float(quantity) * float(entry_price)

        if not PURE_EXECUTOR_MODE:
            max_protective = int(float(os.environ.get("MAX_PROTECTIVE_ORDERS_PER_SYMBOL", "40") or 40))
            if max_protective > 0:
                try:
                    protective_now = await self._get_protective_orders()
                except Exception as _e:
                    EXCEPTION_LOG.record("_handle_open.preflight_get_protective", _e)
                    protective_now = []
                if len(protective_now) > max_protective:
                    self._logger.warning(
                        "[%s] Open blocked: excessive protective orders before open (count=%d > %d). Forcing cleanup first.",
                        self.symbol,
                        len(protective_now),
                        max_protective,
                    )
                    try:
                        await self._cancel_orders(context="OPEN_PREFLIGHT", scope="protective_only")
                        await asyncio.sleep(0.3)
                    except Exception as e:
                        self._logger.warning("[%s] cancel protective preflight failed: %s", self.symbol, e)
                    try:
                        protective_after = await self._get_protective_orders()
                    except Exception as _e:
                        EXCEPTION_LOG.record("_handle_open.preflight_get_protective_after", _e)
                        protective_after = []
                    if len(protective_after) > max_protective:
                        self._record_open_signal(
                            evt,
                            "rejected",
                            f"BlockedByRisk:ExcessiveProtectiveOrders:{len(protective_after)}",
                        )
                        self.trader.abort_open()
                        return None

        side = "BUY" if evt_side == "LONG" else "SELL"
        position_side = self._exchange_position_side(evt_side)
        if not position_side:
            self._logger.warning("[%s] POSITION_MODE_UNKNOWN: skip open sizing", self.symbol)
            try:
                self.trader.abort_open()
            except Exception:
                pass
            return None
        src_cluster = str(getattr(evt, "engine_source", "") or "").upper().strip() or "MR"
        if src_cluster != "TREND" and self.state_writer is not None:
            try:
                from engine.live.mr_cluster import evaluate_mr_cluster, stop_risk_usd
                from engine.live.order_intent import get_store

                real_risk = stop_risk_usd(
                    entry=float(entry_price),
                    stop=float(getattr(evt, "stop_loss", 0.0) or stop_loss),
                    qty=float(quantity),
                    fallback=0.0,
                )
                ok_c, why_c = evaluate_mr_cluster(
                    symbol=str(self.symbol or "").upper(),
                    side=str(evt_side or ""),
                    engine=src_cluster,
                    new_stop_risk=real_risk,
                    state_writer=self.state_writer,
                    wallet=float(balance or 0.0),
                    entry=float(entry_price),
                    stop=float(getattr(evt, "stop_loss", 0.0) or stop_loss),
                    leverage=int(getattr(evt, "target_leverage", 0) or getattr(self, "leverage", 0) or 0),
                )
                if not ok_c:
                    self._logger.warning("[%s] BLOCKED MR cluster after sizing: %s", self.symbol, why_c)
                    self._record_open_signal(evt, "rejected", why_c)
                    self.trader.abort_open()
                    return None
            except Exception as _e:
                EXCEPTION_LOG.record("main.cluster_after_sizing", _e)
                self._record_open_signal(evt, "rejected", "MrCluster:check_failed")
                self.trader.abort_open()
                return None
        if not self._admit_sized_risk(
            evt,
            evt_side=evt_side,
            engine=src_cluster,
            planned_risk=float(final_stop_risk),
            quantity=float(quantity),
            state_dir=budget_state_dir,
            entry=float(entry_price),
            stop=float(sl_for_risk),
            allowed=float(allowed_risk),
        ):
            return None
        return {
            "balance": balance,
            "entry_price": entry_price,
            "stop_loss": float(getattr(evt, "stop_loss", 0.0) or stop_loss),
            "stop_distance": stop_distance,
            "quantity": float(quantity),
            "notional": float(notional),
            "side": str(side),
            "position_side": str(position_side),
            "risk_budget_usd": float(final_stop_risk),
            "risk_key": str(getattr(self, "_risk_key", "") or ""),
        }

    async def _phase_open_execute_market(self, evt: TradeEvent, *, evt_side: str, ctx: dict) -> tuple[Any, str] | None:
        side = str(ctx.get("side") or "")
        position_side = str(ctx.get("position_side") or "")
        quantity = float(ctx.get("quantity") or 0.0)

        # 数量上限检查: 从 exchangeInfo 查 maxQty, 超限则截断 (避免 -4005)
        try:
            max_qty = await self._get_symbol_max_qty(self.symbol)
            if max_qty > 0 and quantity > max_qty:
                self._logger.warning(
                    "[%s] Quantity %.4f > maxQty %.4f, truncating to maxQty",
                    self.symbol, quantity, max_qty,
                )
                quantity = float(max_qty)
                ctx["quantity"] = quantity
        except Exception as _e:
            EXCEPTION_LOG.record("main.open_max_qty_check", _e)

        self._logger.info(
            "[%s] LIVE: Opening %s, qty=%.6f @ %.8f",
            self.symbol,
            side,
            quantity,
            float(getattr(evt, "entry_price", 0.0) or 0.0),
        )

        open_coid = str(getattr(self, "_open_intent_coid", "") or getattr(self, "_last_open_client_order_id", "") or "").strip()
        if not open_coid:
            open_coid = self._persist_open_intent(evt, evt_side=evt_side)
        from engine.live.portfolio_risk_budget import (
            ORDER_TERMINAL,
            ST_SUBMITTED,
            ST_UNKNOWN,
            mark_reservation,
            rekey_reservation,
            release_reservation,
            transfer_fill,
        )

        risk_dir = Path(getattr(self.state_writer, "_dir", DASHBOARD_STATE_DIR))
        risk_key = str(ctx.get("risk_key") or "")
        if not risk_key:
            self._logger.error("[%s] no risk reservation before submit; refusing open", self.symbol)
            self._record_open_signal(evt, "rejected", "RiskBudget:NO_RESERVATION")
            self.trader.abort_open()
            return None
        if open_coid and open_coid != risk_key:
            if not rekey_reservation(risk_dir, risk_key, open_coid):
                self._logger.error("[%s] risk reservation rekey not persisted; refusing open", self.symbol)
                self._record_open_signal(evt, "rejected", "RiskBudget:LEDGER_WRITE_FAILED")
                self.trader.abort_open()
                return None
            risk_key = open_coid
            self._risk_key = risk_key
        if not mark_reservation(risk_dir, risk_key, ST_SUBMITTED):
            self._logger.error("[%s] SUBMITTED not persisted; refusing open", self.symbol)
            self._record_open_signal(evt, "rejected", "RiskBudget:LEDGER_WRITE_FAILED")
            self.trader.abort_open()
            return None
        sid = str(getattr(self.trader, "_pending_signal_id", "") or "").strip()
        self._mark_submit_attempt(evt_side=evt_side, coid=open_coid, signal_id=sid)
        order = await self.client.place_market_order(
            self.symbol,
            side,
            quantity,
            position_side=position_side,
            client_order_id=open_coid,
        )
        from engine.order_reconcile import order_error_is_ambiguous

        # A later attempt's clean reject never settles an earlier ambiguous one.
        first_ambiguous = bool(order.error) and bool(order_error_is_ambiguous(str(order.error)))
        # -4061: positionSide mismatches account mode — refresh mode and retry once
        if order.error and "-4061" in str(order.error):
            try:
                await self.client.get_position_mode()
                retry_ps = self._exchange_position_side(evt_side)
                if not retry_ps:
                    self._logger.error("[%s] -4061 and POSITION_MODE_UNKNOWN: not retrying with BOTH", self.symbol)
                else:
                    position_side = retry_ps
                    ctx["position_side"] = position_side
                    self._logger.warning(
                        "[%s] -4061 positionSide mismatch; retrying with positionSide=%s (hedge=%s)",
                        self.symbol,
                        position_side,
                        self.client.hedge_mode,
                    )
                    order = await self.client.place_market_order(
                        self.symbol,
                        side,
                        quantity,
                        position_side=position_side,
                        client_order_id=open_coid,
                    )
            except Exception as e:
                self._logger.warning("[%s] -4061 retry failed: %s", self.symbol, e)
        if order.error and should_attempt_open_reconcile(order.error):
            err0 = str(order.error or "")
            try:
                rec = await reconcile_market_open_order(
                    self.client,
                    self.symbol,
                    client_order_id=open_coid,
                    intended_long=(evt_side == "LONG"),
                    expected_qty=float(quantity or 0.0),
                    logger=self._logger,
                )
            except Exception as _re:
                self._logger.warning("[%s] Open reconcile raised: %s", self.symbol, _re)
                rec = None
            if rec is not None and not getattr(rec, "error", None):
                try:
                    self._record_execution_event(
                        stage="order",
                        event="RECONCILED_AFTER_CLIENT_ERROR",
                        reason=err0[:240],
                        side=evt_side,
                        client_order_id=open_coid,
                        order_id=int(getattr(rec, "order_id", 0) or 0),
                        position_lifecycle_id=open_coid,
                    )
                except Exception as _e:
                    EXCEPTION_LOG.record("_handle_open.reconcile_after_client_error.record_execution_event", _e)
                order = rec

        self._last_open_order_id = int(getattr(order, "order_id", 0) or 0)
        self._last_open_client_order_id = str(getattr(order, "client_order_id", "") or open_coid)
        if order.error:
            self._logger.error("[%s] Order failed: %s", self.symbol, order.error)
            self.state.position_open = False
            self._record_open_signal(
                evt,
                "rejected",
                f"OrderFailed:{order.error}",
                order_id=self._last_open_order_id,
                client_order_id=self._last_open_client_order_id,
            )
            self.trader.abort_open()
            # 超时等「模糊错误」且对账未能确认 → 订单状态 UNKNOWN：
            # 交易所可能已成交（裸仓），立即从交易所回读领回管理，而不是只当失败。
            try:
                ambiguous = first_ambiguous or bool(order_error_is_ambiguous(str(order.error)))
            except Exception as _e:
                EXCEPTION_LOG.record("open.order_error_classify", _e)
                ambiguous = True
            try:
                if ambiguous:
                    mark_reservation(risk_dir, risk_key, ST_UNKNOWN)
                else:
                    release_reservation(risk_dir, risk_key, why="ORDER_REJECTED")
            except Exception as _e:
                EXCEPTION_LOG.record("open.risk_reservation_after_error", _e)
            try:
                if ambiguous:
                    self._record_execution_event(
                        stage="order",
                        event="ORDER_UNKNOWN",
                        reason=f"ambiguous error; reconciling from exchange|err={str(order.error)[:200]}",
                        side=evt_side,
                        client_order_id=str(self._last_open_client_order_id or ""),
                        order_id=int(self._last_open_order_id or 0),
                        position_lifecycle_id=str(open_coid or ""),
                    )
                    await self.sync_position_from_exchange()
            except Exception as _e:
                EXCEPTION_LOG.record("open.order_unknown_selfheal", _e)
            return None

        self._record_execution_event(
            stage="order",
            event="ORDER_SUBMIT_ACK",
            side=evt_side,
            client_order_id=self._last_open_client_order_id,
            order_id=self._last_open_order_id,
            position_lifecycle_id=open_coid,
        )
        try:
            from engine.live.order_intent import get_store
            store = get_store(Path(getattr(self.state_writer, "_dir", DASHBOARD_STATE_DIR)))
            store.mark_status(getattr(self, "_open_intent_id", "") or "", "ACK", order_state="ACK")
            found = store.get_by_coid(str(self._last_open_client_order_id or open_coid))
            if found is not None:
                store.mark_status(found.intent_id, "ACK", order_state="ACK")
                self._open_intent_id = found.intent_id
        except Exception as _e:
            EXCEPTION_LOG.record("main.mark_ack_store", _e)
        self.state.position_open = True
        fill_px = 0.0
        try:
            fill_px = float(getattr(order, "avg_price", 0.0) or 0.0)
        except (TypeError, ValueError):
            fill_px = 0.0
        if fill_px <= 0:
            try:
                fill_px = float(getattr(self.state, "last_price", 0.0) or 0.0)
            except (TypeError, ValueError):
                fill_px = 0.0
        fill_px = self._apply_live_fill_price(evt, fill_price=fill_px, evt_side=evt_side)
        self.state.entry_price = float(fill_px or getattr(evt, "entry_price", 0.0) or self.state.entry_price or 0.0)
        self.state.unrealized_pnl = 0.0
        self.trader.set_actual_leverage(self.leverage)
        self._logger.info(
            "[%s] Order filled: id=%s avg_price=%.8f",
            self.symbol,
            order.order_id,
            float(order.avg_price) if order.avg_price else 0,
        )
        self._last_open_fill_ts = time.time()
        if float(fill_px or 0.0) > 0:
            self._last_open_fill_price = float(fill_px)
        filled_qty = 0.0
        try:
            filled_qty = float(getattr(order, "executed_qty", 0.0) or 0.0)
        except (TypeError, ValueError):
            filled_qty = 0.0
        if filled_qty <= 0:
            filled_qty = float(quantity or 0.0)
        if filled_qty > 0:
            self._last_open_fill_qty = filled_qty
        # Only an exchange-reported executed qty moves risk to the book. An ACK
        # without it leaves the reservation for reconcile_reservations.
        try:
            ack_status = str(getattr(order, "status", "") or "").upper()
            ack_qty = float(getattr(order, "executed_qty", 0.0) or 0.0) if ack_status else 0.0
            if ack_status and ack_qty > 0:
                moved = transfer_fill(
                    risk_dir,
                    risk_key,
                    filled_qty=ack_qty,
                    avg_price=float(getattr(order, "avg_price", 0.0) or 0.0),
                    done=ack_status in ORDER_TERMINAL,
                    stop=float(getattr(evt, "stop_loss", 0.0) or 0.0),
                )
                if moved.get("over_budget"):
                    self._record_execution_event(
                        stage="risk",
                        event="RISK_BUDGET_BREACH",
                        reason=f"actual={moved.get('actual_risk', 0.0):.4f}>allowed={float(ctx.get('risk_budget_usd') or 0.0):.4f}",
                        side=evt_side,
                        client_order_id=open_coid,
                        position_lifecycle_id=open_coid,
                    )
        except Exception as _e:
            EXCEPTION_LOG.record("open.risk_transfer_fill", _e)
        if str(getattr(evt, "engine_source", "") or "MR").upper().strip() != "TREND":
            try:
                from engine.live.mr_cluster import record_mr_open, stop_risk_usd

                opened_risk = stop_risk_usd(
                    entry=float(fill_px or getattr(evt, "entry_price", 0.0) or 0.0),
                    stop=float(getattr(evt, "stop_loss", 0.0) or 0.0),
                    qty=float(quantity or 0.0),
                    fallback=0.0,
                )
                record_mr_open(str(self.symbol or ""), str(evt_side or ""), opened_risk)
            except Exception as _e:
                EXCEPTION_LOG.record("open.record_mr_open_after_fill", _e)
        return order, open_coid

    def _apply_live_fill_price(self, evt: TradeEvent, *, fill_price: float, evt_side: str) -> float:
        """Reprice stop/risk from exchange fill (or last mark), never from closed bar.open."""
        px = float(fill_price or 0.0)
        if px <= 0:
            return float(getattr(evt, "entry_price", 0.0) or 0.0)
        risk = float(getattr(evt, "risk_distance", 0.0) or 0.0)
        old_entry = float(getattr(evt, "entry_price", 0.0) or 0.0)
        old_sl = float(getattr(evt, "stop_loss", 0.0) or 0.0)
        if risk <= 1e-12 and old_entry > 0 and old_sl > 0:
            risk = abs(old_entry - old_sl)
        evt.entry_price = px
        try:
            evt.entry_price_raw = px
        except Exception:
            pass
        if risk > 1e-12:
            if str(evt_side or "").upper() == "LONG":
                evt.stop_loss = px - risk
            else:
                evt.stop_loss = px + risk
            evt.risk_distance = risk
        pos = getattr(self.trader, "_position", None)
        if pos is not None:
            pos.entry_price = px
            try:
                pos.entry_price_raw = px
            except Exception:
                pass
            if risk > 1e-12:
                pos.stop_loss = float(evt.stop_loss)
                pos.risk_distance = risk
                try:
                    pos.initial_stop_loss = float(evt.stop_loss)
                except Exception:
                    pass
        return px

    async def _phase_open_protective_stop(self, evt: TradeEvent, *, evt_side: str, ctx: dict, order: Any, open_coid: str) -> Any | None:
        quantity = float(ctx.get("quantity") or 0.0)
        position_side = str(ctx.get("position_side") or "")
        try:
            await self._cancel_orders(context="OPEN_POSTFILL", scope="protective_only")
        except Exception as e:
            self._logger.warning("[%s] cancel protective before SL: %s", self.symbol, e)

        sl_side = "SELL" if evt_side == "LONG" else "BUY"
        sl_qty = float(order.executed_qty) if order.executed_qty > 0 else float(quantity)

        async def _exchange_already_flat(context: str) -> bool:
            if not self.client:
                return False
            try:
                live = await self.client.get_position(self.symbol)
            except Exception as e:
                self._logger.warning(
                    "[%s] live position recheck before SL failed (%s): %s",
                    self.symbol,
                    context,
                    e,
                )
                return False
            amt = 0.0 if not live else abs(float(live.get("positionAmt", 0) or 0.0))
            if amt > 1e-12:
                return False
            self._logger.warning("[%s] skip STOP_MARKET: exchange already flat (%s)", self.symbol, context)
            try:
                self._last_close_fill_ts = time.time()
            except Exception:
                pass
            self._clear_open_fill_mark()
            try:
                self.trader.force_flatten()
                self.trader.confirm_flatten_complete()
            except Exception:
                pass
            self.state.position_open = False
            self.state.entry_price = 0.0
            self.state.unrealized_pnl = 0.0
            return True
        fill_entry_time = time.time()
        self.trader.confirm_open_filled(
            entry_time=fill_entry_time,
            quantity=sl_qty,
            entry_price=float(getattr(evt, "entry_price", 0.0) or 0.0),
            stop_loss=float(getattr(evt, "stop_loss", 0.0) or 0.0),
        )
        self._last_open_fill_ts = time.time()
        self._last_open_fill_price = float(getattr(evt, "entry_price", 0.0) or 0.0) or (
            float(order.avg_price) if float(getattr(order, "avg_price", 0.0) or 0.0) > 0 else 0.0
        )
        self._last_open_fill_qty = float(sl_qty or 0.0)
        self._last_order_qty = sl_qty
        self._last_open_ts = time.time()
        self._record_execution_event(
            stage="fill",
            event="ORDER_FILLED",
            side=evt_side,
            reason="market_open",
            client_order_id=self._last_open_client_order_id,
            order_id=self._last_open_order_id,
            position_lifecycle_id=open_coid,
            fill_price=float(self._last_open_fill_price or 0.0),
            fill_qty=float(self._last_open_fill_qty or 0.0),
        )
        if LIVE_ENABLE_GRM:
            try:
                grm = get_global_risk_manager()
                px0 = float(self._last_open_fill_price or 0.0)
                qty0 = float(self._last_open_fill_qty or 0.0)
                notional0 = float(px0 * qty0) if px0 > 0 and qty0 > 0 else 0.0
                lev0 = int(self.leverage or 0)
                margin0 = float(notional0 / float(lev0)) if notional0 > 0 and lev0 > 0 else 0.0
                omega0 = float(getattr(evt, "omega", 0.0) or getattr(self.trader, "_cur_omega", 0.0) or 0.0)
                tier0 = str(getattr(evt, "signal_tier", "") or getattr(self.trader, "signal_tier", "") or "").upper() or str(grm.get_tier(omega0))
                grm.add_position(CoinPosition(
                    symbol=str(self.symbol).upper(),
                    notional=float(notional0),
                    margin=float(margin0),
                    leverage=float(lev0),
                    omega=float(omega0),
                    tier=str(tier0),
                ))
            except Exception as _e:
                EXCEPTION_LOG.record("_handle_open.grm_add_position", _e)

        try:
            if float(getattr(evt, "stop_loss", 0.0) or 0.0) <= 0.0:
                self._logger.error("[%s] Missing physical stop_loss on OPEN fill. Emergency closing.", self.symbol)
                try:
                    self._record_execution_event(
                        stage="order",
                        event="STOP_MISSING",
                        side=evt_side,
                        reason="stop_loss<=0",
                        client_order_id=self._last_open_client_order_id,
                        order_id=self._last_open_order_id,
                        position_lifecycle_id=open_coid,
                    )
                except Exception as _e:
                    EXCEPTION_LOG.record("_handle_open.stop_missing.record_execution_event", _e)
                self._enter_unprotected(
                    reason="stop_loss<=0",
                    side=evt_side,
                    client_order_id=str(self._last_open_client_order_id or ""),
                    order_id=int(self._last_open_order_id or 0),
                    position_lifecycle_id=open_coid,
                )
                await self._emergency_close_with_evidence(
                    context="missing stop_loss",
                    side=evt_side,
                )
                self._record_open_signal(
                    evt,
                    "rejected",
                    "StopLossPlacementFailed:stop_loss_missing",
                    order_id=self._last_open_order_id,
                    client_order_id=self._last_open_client_order_id,
                )
                return None
            sl_coid_sl = ""
            try:
                sl_coid_sl = self._make_client_order_id("S")
            except Exception:
                sl_coid_sl = ""
            try:
                await self._cancel_orders(context="OPEN_SL_REFRESH", scope="protective_only")
            except Exception as _e:
                EXCEPTION_LOG.record("_handle_open.open_sl_refresh.cancel_orders", _e)
            if await _exchange_already_flat("OPEN_SL"):
                return None
            self._record_execution_event(
                stage="order",
                event="PROTECTION_SUBMIT_ATTEMPT",
                reason="stop_market",
                side=evt_side,
                client_order_id=sl_coid_sl,
                position_lifecycle_id=open_coid,
            )
            sl_order = await self.client.place_stop_market_order(
                symbol=self.symbol,
                side=sl_side,
                quantity=sl_qty,
                stop_price=float(evt.stop_loss),
                position_side=position_side,
                client_order_id=sl_coid_sl,
            )
            sl_order = await self._reconcile_stop_result(
                sl_order,
                sl_side=sl_side,
                position_side=position_side,
                stop_price=float(evt.stop_loss),
                client_order_id=sl_coid_sl,
                context="OPEN_SL",
            )
            if sl_order.error and is_max_stop_limit_error(str(sl_order.error)):
                try:
                    freed = await self._release_orphan_stop_slots()
                except Exception as _fe:
                    EXCEPTION_LOG.record("_handle_open.release_orphan_stops", _fe)
                    freed = 0
                self._logger.warning(
                    "[%s] STOP cap -4045: cancelled %d orphan algo stops, retrying SL",
                    self.symbol,
                    int(freed or 0),
                )
                try:
                    sl_coid_sl = self._make_client_order_id("S")
                except Exception:
                    sl_coid_sl = sl_coid_sl or ""
                if await _exchange_already_flat("OPEN_SL_4045_RETRY"):
                    return None
                sl_order = await self.client.place_stop_market_order(
                    symbol=self.symbol,
                    side=sl_side,
                    quantity=sl_qty,
                    stop_price=float(evt.stop_loss),
                    position_side=position_side,
                    client_order_id=sl_coid_sl,
                )
                sl_order = await self._reconcile_stop_result(
                    sl_order,
                    sl_side=sl_side,
                    position_side=position_side,
                    stop_price=float(evt.stop_loss),
                    client_order_id=sl_coid_sl,
                    context="OPEN_SL_4045_RETRY",
                )
            if sl_order.error:
                from engine.live.protection_slots import (
                    STATUS_ORDER_REJECT,
                    STATUS_QUERY_UNKNOWN,
                    classify_protection_error,
                    mark_protection_liability,
                    mark_protection_restore_pending,
                )

                kind = classify_protection_error(str(sl_order.error or ""))
                self._logger.error("[%s] Failed to place STOP_MARKET SL: %s kind=%s", self.symbol, sl_order.error, kind)
                if kind in {STATUS_ORDER_REJECT, STATUS_QUERY_UNKNOWN}:
                    mark_protection_liability(
                        str(self.symbol or ""),
                        status=kind,
                        reason=f"StopLossPlacementFailed:{sl_order.error}",
                        side=evt_side,
                    )
                    mark_protection_restore_pending(
                        str(self.symbol or ""),
                        reason=f"StopLossPlacementFailed:{sl_order.error}",
                    )
                    self._record_execution_event(
                        stage="order",
                        event="STOP_ORDER_REJECT" if kind == STATUS_ORDER_REJECT else "PROTECTION_QUERY_UNKNOWN",
                        side=evt_side,
                        reason=str(sl_order.error or "")[:400],
                        client_order_id=str(self._last_open_client_order_id or ""),
                        order_id=int(self._last_open_order_id or 0),
                        position_lifecycle_id=open_coid,
                    )
                    self._record_open_signal(
                        evt,
                        "opened",
                        f"StopLossOccupied:{kind}:{sl_order.error}",
                        order_id=self._last_open_order_id,
                        client_order_id=self._last_open_client_order_id,
                    )
                    if kind == STATUS_ORDER_REJECT and "-2021" in str(sl_order.error or ""):
                        try:
                            await self._assess_stop_reject(
                                side=evt_side,
                                stop=float(evt.stop_loss),
                                error=str(sl_order.error or ""),
                            )
                        except Exception as _e:
                            EXCEPTION_LOG.record("_handle_open.stop_reject_assess", _e)
                    if kind == STATUS_QUERY_UNKNOWN:
                        try:
                            from engine.live.protection_slots import escalate_unconfirmed_protection

                            escalate_unconfirmed_protection(
                                str(self.symbol or ""),
                                state_dir=Path(getattr(self.state_writer, "_dir", DASHBOARD_STATE_DIR)),
                                force=True,
                            )
                        except Exception as _e:
                            EXCEPTION_LOG.record("_handle_open.protection_query_unknown_escalate", _e)
                    return sl_order
                self._logger.error("[%s] CRITICAL: Position would be unprotected. Closing immediately.", self.symbol)
                self._enter_unprotected(
                    reason=f"StopLossPlacementFailed:{sl_order.error}",
                    side=evt_side,
                    client_order_id=str(self._last_open_client_order_id or ""),
                    order_id=int(self._last_open_order_id or 0),
                    position_lifecycle_id=open_coid,
                )
                await self._emergency_close_with_evidence(
                    context=f"SL placement failure:{sl_order.error}",
                    side=evt_side,
                )
                self._record_open_signal(
                    evt,
                    "rejected",
                    f"StopLossPlacementFailed:{sl_order.error}",
                    order_id=self._last_open_order_id,
                    client_order_id=self._last_open_client_order_id,
                )
                return None
            self._logger.info(
                "[%s] STOP_MARKET SL placed: id=%s stop=%.8f qty=%.6f",
                self.symbol,
                sl_order.order_id,
                float(evt.stop_loss),
                sl_qty,
            )
            try:
                ok = False
                for _ in range(2):
                    orders = await self._get_protective_orders()
                    if self._has_matching_stop_order(
                        orders,
                        side=sl_side,
                        position_side=position_side,
                        stop_price=float(evt.stop_loss),
                        quantity=float(sl_qty),
                    ):
                        ok = True
                        break
                    await asyncio.sleep(0.6)
                if not ok:
                    try:
                        await self._cancel_orders(context="OPEN_SL_VERIFY_RETRY", scope="protective_only")
                    except Exception as _e:
                        EXCEPTION_LOG.record("_handle_open.open_sl_verify_retry.cancel_orders", _e)
                    sl_coid_retry = ""
                    try:
                        sl_coid_retry = self._make_client_order_id("S")
                    except Exception:
                        sl_coid_retry = ""
                    sl2 = await self.client.place_stop_market_order(
                        symbol=self.symbol,
                        side=sl_side,
                        quantity=sl_qty,
                        stop_price=float(evt.stop_loss),
                        position_side=position_side,
                        client_order_id=sl_coid_retry,
                    )
                    sl2 = await self._reconcile_stop_result(
                        sl2,
                        sl_side=sl_side,
                        position_side=position_side,
                        stop_price=float(evt.stop_loss),
                        client_order_id=sl_coid_retry,
                        context="OPEN_SL_RETRY",
                    )
                    if getattr(sl2, "error", None):
                        ok = False
                    else:
                        for _ in range(2):
                            orders = await self._get_protective_orders()
                            if self._has_matching_stop_order(
                                orders,
                                side=sl_side,
                                position_side=position_side,
                                stop_price=float(evt.stop_loss),
                                quantity=float(sl_qty),
                            ):
                                ok = True
                                break
                            await asyncio.sleep(0.6)
                if not ok:
                    self._logger.error("[%s] STOP_MARKET SL verify failed (missing on exchange). Closing immediately.", self.symbol)
                    self._enter_unprotected(
                        reason="StopLossPlacementFailed:verify_missing",
                        side=evt_side,
                        client_order_id=str(self._last_open_client_order_id or ""),
                        order_id=int(self._last_open_order_id or 0),
                        position_lifecycle_id=open_coid,
                    )
                    await self._emergency_close_with_evidence(
                        context="SL verify failure",
                        side=evt_side,
                    )
                    self._record_open_signal(
                        evt,
                        "rejected",
                        "StopLossPlacementFailed:verify_missing",
                        order_id=self._last_open_order_id,
                        client_order_id=self._last_open_client_order_id,
                    )
                    return None
            except Exception as _e:
                EXCEPTION_LOG.record("_handle_open.stop_verify", _e)
                self._logger.error(
                    "[%s] PROTECTION_VERIFY_UNKNOWN: %s — not writing STOP_PLACED",
                    self.symbol,
                    _e,
                )
                self._record_execution_event(
                    stage="order",
                    event="PROTECTION_VERIFY_UNKNOWN",
                    side=evt_side,
                    reason=str(_e)[:400],
                    client_order_id=str(getattr(sl_order, "client_order_id", "") or ""),
                    order_id=int(getattr(sl_order, "order_id", 0) or 0),
                    position_lifecycle_id=open_coid,
                )
                self._last_stop_placed_ts = 0.0
                self._enter_unprotected(
                    reason=f"PROTECTION_VERIFY_UNKNOWN:{_e}",
                    side=evt_side,
                    client_order_id=str(self._last_open_client_order_id or ""),
                    order_id=int(self._last_open_order_id or 0),
                    position_lifecycle_id=open_coid,
                )
                try:
                    from engine.live.protection_slots import escalate_unconfirmed_protection

                    escalate_unconfirmed_protection(
                        str(self.symbol or ""),
                        state_dir=Path(getattr(self.state_writer, "_dir", DASHBOARD_STATE_DIR)),
                        force=True,
                    )
                except Exception as _es:
                    EXCEPTION_LOG.record("_handle_open.protection_verify_unknown_escalate", _es)
                try:
                    sl_order.error = f"PROTECTION_VERIFY_UNKNOWN:{_e}"
                except Exception:
                    pass
                return sl_order
            self._last_stop_placed_ts = time.time()
            self._record_execution_event(
                stage="order",
                event="STOP_PLACED",
                side=evt_side,
                reason=f"stop={float(evt.stop_loss):.8f}",
                client_order_id=str(getattr(sl_order, "client_order_id", "") or ""),
                order_id=int(getattr(sl_order, "order_id", 0) or 0),
                position_lifecycle_id=open_coid,
            )
            try:
                from engine.live.protection_slots import clear_unprotected, release_protection_slot

                clear_unprotected(str(self.symbol or ""))
                release_protection_slot(str(self.symbol or ""))
            except Exception as _e:
                EXCEPTION_LOG.record("_handle_open.stop_placed.release_slot", _e)
            return sl_order
        except Exception as e:
            self._logger.error("[%s] STOP_MARKET SL placement exception: %s", self.symbol, e)
            self._logger.error("[%s] CRITICAL: Position would be unprotected. Closing immediately.", self.symbol)
            self._enter_unprotected(
                reason=f"StopLossPlacementFailed:{e}",
                side=evt_side,
                client_order_id=str(self._last_open_client_order_id or ""),
                order_id=int(self._last_open_order_id or 0),
                position_lifecycle_id=open_coid,
            )
            await self._emergency_close_with_evidence(
                context=f"SL placement exception:{e}",
                side=evt_side,
            )
            self._record_open_signal(
                evt,
                "rejected",
                f"StopLossPlacementException:{e}",
                order_id=self._last_open_order_id,
                client_order_id=self._last_open_client_order_id,
            )
            return None

    async def _phase_open_audit_and_record(self, evt: TradeEvent, *, evt_side: str, open_coid: str, order: Any) -> None:
        try:
            from engine.hermes_entry_audit import maybe_entry_audit
            btc_state = BTCDirectionManager.get_instance()
            symbol_bias0 = self.trader.get_symbol_bias() if getattr(self, "trader", None) else "FLAT"
            now_ts = time.time()
            bar_ts_ms = int(float(getattr(evt, "timestamp", 0.0) or 0.0))
            if 0 < bar_ts_ms < 10_000_000_000:
                bar_ts_ms *= 1000
            extra = {
                "instruction_source": str(getattr(evt, "instruction_source", "") or ""),
                "signal_tier": str(getattr(evt, "signal_tier", "") or ""),
                "omega": float(getattr(evt, "omega", 0.0) or getattr(self.trader, "_cur_omega", 0.0) or 0.0),
                "vol_ratio": float(getattr(evt, "vol_ratio", 0.0) or getattr(self.trader, "_cur_vol_ratio", 0.0) or 0.0),
                "risk_distance": float(getattr(evt, "risk_distance", 0.0) or 0.0),
                "stop_loss": float(getattr(evt, "stop_loss", 0.0) or 0.0),
                "btc_trend_bias": str(BTCDirectionManager.get_trend_bias() or "FLAT"),
                "btc_price": float(getattr(btc_state, "price", 0.0) or 0.0),
                "btc_ema_50": float(getattr(btc_state, "ema_50", 0.0) or 0.0),
                "btc_ema_200": float(getattr(btc_state, "ema_200", 0.0) or 0.0),
                "btc_omega": float(getattr(btc_state, "omega", 0.0) or 0.0),
                "btc_vol_ratio": float(getattr(btc_state, "vol_ratio", 0.0) or 0.0),
                "symbol_bias": str(symbol_bias0 or "FLAT"),
                "h_max_4h": float(getattr(self.trader, "_cur_h_max_4h", 0.0) or 0.0),
                "l_min_4h": float(getattr(self.trader, "_cur_l_min_4h", 0.0) or 0.0),
                "order_id": int(self._last_open_order_id or 0),
                "client_order_id": str(self._last_open_client_order_id or ""),
                "position_lifecycle_id": str(open_coid or ""),
            }
            try:
                from engine.breadth_manager import BreadthManager

                bs = BreadthManager.get_instance().snapshot()
                extra["breadth_mode"] = str(bs.mode or "UNKNOWN")
                extra["breadth_up_ratio"] = float(bs.up_ratio or 0.0)
                extra["breadth_ref_midnight_ms"] = int(bs.ref_midnight_ms or 0)
                extra["breadth_change_pct"] = float(bs.change_pct.get(str(self.symbol).upper(), 0.0) or 0.0)
            except Exception as _e:
                EXCEPTION_LOG.record("_handle_open.entry_audit_breadth", _e)
            try:
                from engine.momentum_manager import MomentumManager
                mm = MomentumManager.get_instance().get_symbol(str(self.symbol).upper())
                if mm is not None:
                    extra["mom_dir"] = str(mm.dir or "FLAT")
                    extra["mom_score"] = float(mm.score or 0.0)
                    extra["mom_dir_8h"] = str(mm.dir_8h or "FLAT")
                    extra["mom_8h"] = float(mm.mom_8h or 0.0)
                    extra["mom_dir_1d"] = str(mm.dir_1d or "FLAT")
                    extra["mom_1d"] = float(mm.mom_1d or 0.0)
            except Exception as _e:
                EXCEPTION_LOG.record("_handle_open.entry_audit_momentum", _e)
            fill_px = 0.0
            for cand in (
                getattr(self, "_last_open_fill_price", 0.0),
                getattr(order, "avg_price", 0.0),
                getattr(evt, "entry_price", 0.0),
                getattr(self.state, "entry_price", 0.0),
            ):
                try:
                    v = float(cand or 0.0)
                except Exception:
                    v = 0.0
                if v > 0:
                    fill_px = v
                    break
            lev = 0.0
            for cand in (getattr(self, "leverage", 0.0), getattr(self.trader, "live_leverage", 0.0)):
                try:
                    v = float(cand or 0.0)
                except Exception:
                    v = 0.0
                if v > 0:
                    lev = v
                    break
            if fill_px <= 0 or lev <= 0:
                self._logger.warning(
                    "[%s] ENTRY_AUDIT skipped: fill_px=%.8f lev=%.4f",
                    self.symbol,
                    float(fill_px),
                    float(lev),
                )
            er = maybe_entry_audit(
                coin=str(self.coin or ""),
                side=str(evt_side or ""),
                pos_id=str(open_coid or ""),
                entry_price=float(fill_px),
                leverage=float(lev),
                bar_ts_ms=int(bar_ts_ms or 0),
                now_ts=float(now_ts),
                policy_llm_enabled=str(os.environ.get("V5_HERMES_ENTRY_AUDIT_USE_LLM", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"},
                snapshot_extra=extra,
            )
            if er is not None:
                self._logger.info(
                    "[%s] ENTRY_AUDIT category=%s score=%.1f reason=%s",
                    self.symbol,
                    str(er.category),
                    float(er.score),
                    str(er.reason)[:180],
                )
                omega0 = float(extra.get("omega") or 0.0)
                exit_score = float(os.environ.get("V5_HERMES_ENTRY_AUDIT_EXIT_SCORE", "30") or 30.0)
                must_exit = bool(float(er.score or 0.0) <= exit_score)
                if (not must_exit) and str(er.category or "").upper() == "COUNTER_TREND":
                    rr = str(er.reason or "")
                    if ("BTC_PRESSURE" in rr or "SYMBOL_PRESSURE" in rr) and (omega0 > 0 and omega0 <= 1.4):
                        must_exit = True
                if must_exit:
                    self._logger.warning(
                        "[%s] ENTRY_AUDIT_EXIT: category=%s score=%.1f reason=%s",
                        self.symbol,
                        str(er.category),
                        float(er.score),
                        str(er.reason)[:180],
                    )
                    try:
                        self._record_execution_event(
                            stage="close",
                            event="ENTRY_AUDIT_EXIT",
                            side=evt_side,
                            reason=f"{str(er.category)}|score={float(er.score):.1f}|{str(er.reason)[:180]}",
                            client_order_id=self._make_client_order_id("C"),
                            order_id=0,
                            position_lifecycle_id=open_coid,
                        )
                    except Exception as _e:
                        EXCEPTION_LOG.record("_handle_open.entry_audit_record_event", _e)
                    await self._emergency_close_with_evidence(
                        context="entry audit exit",
                        side=evt_side,
                    )
                    await self._sync_dashboard_state_after_trade("entry_audit_exit")
                    return
                if str(er.model_used or "") == "ASYNC_PENDING":
                    self._entry_audit_async_id = str(er.audit_id)
                    self._entry_audit_async_pos_id = str(open_coid or "")
                    self._entry_audit_async_side = str(evt_side or "")
                    self._entry_audit_async_omega = float(omega0)
        except Exception as _e:
            EXCEPTION_LOG.record("_handle_open.entry_audit_outer", _e)

        await self._sync_dashboard_state_after_trade("open_fill")

        actual_entry = float(order.avg_price) if order.avg_price else float(evt.entry_price or 0.0)
        if self.state_writer:
            try:
                from dashboard.state import SignalRecord
                signal = SignalRecord(
                    timestamp=time.time(),
                    symbol=self.symbol,
                    signal_type="V5_TREND" if str(getattr(evt, "engine_source", "") or "").upper() == "TREND" else "V5",
                    side=evt_side,
                    order_id=int(getattr(order, "order_id", 0) or 0),
                    client_order_id=str(getattr(order, "client_order_id", "") or self._last_open_client_order_id),
                    omega=evt.omega if hasattr(evt, "omega") else 0.0,
                    entry_price=actual_entry,
                    action="executed",
                    reject_reason="executed",
                    signal_tier=str(getattr(evt, "signal_tier", "") or getattr(self.trader, "signal_tier", "")),
                )
                self.state_writer.record_signal(signal)
                self.state_writer.flush()
            except Exception as e:
                self._logger.warning("[%s] record executed signal failed after fill: %s", self.symbol, e)

    async def _handle_open(self, evt: TradeEvent) -> None:
        """Handle an open event from V4LiveTrader (V5 logic)."""
        evt_side = _evt_side_value(evt)
        symbol_upper = str(self.symbol or "").upper()
        if self.orphan_only:
            self._logger.warning(
                "[%s] Open blocked: orphan_only agent (exit management only)",
                self.symbol,
            )
            self._record_open_signal(evt, "rejected", "BlockedByRisk:OrphanOnly")
            try:
                self.trader.abort_open()
            except Exception as _e:
                EXCEPTION_LOG.record("_handle_open.orphan_only_abort", _e)
            return
        from engine.live.exec_safety import last_mile_trend_open_blocked

        blocked_lm, why_lm = last_mile_trend_open_blocked(
            side=evt_side,
            engine_source=str(getattr(evt, "engine_source", "") or ""),
            entry_mode=str(getattr(evt, "entry_mode", "") or ""),
            symbol=symbol_upper,
        )
        if blocked_lm:
            self._logger.warning("[%s] BLOCKED last-mile before persist: %s", self.symbol, why_lm)
            self._record_open_signal(evt, "rejected", why_lm)
            try:
                self.trader.abort_open()
            except Exception as _e:
                EXCEPTION_LOG.record("_handle_open.last_mile_abort", _e)
            self._release_trend_if_rejected(evt, "last_mile")
            return
        state_dir = Path(getattr(self.state_writer, "_dir", DASHBOARD_STATE_DIR))
        if not await self._pre_open_checks(evt, evt_side=evt_side, symbol_upper=symbol_upper, state_dir=state_dir):
            self._release_trend_if_rejected(evt, "pre_open")
            return

        from engine.live.position_caps import release_open_slot
        from engine.live.order_intent import get_store
        from engine.live.order_worker import enqueue_open_intent
        intent_ok = False
        try:
            open_coid = self._persist_open_intent(evt, evt_side=evt_side)
            self._open_intent_coid = open_coid
            store = get_store(state_dir, persist=self._persist_fn(evt_side=evt_side, coid=open_coid))
            intent = store.get_by_coid(open_coid) or store.get_by_signal(
                str(getattr(self.trader, "_pending_signal_id", "") or "").strip()
            )
            if intent is None:
                raise RuntimeError("intent_persist_missing")
            self._open_intent_id = intent.intent_id
            self._open_intent_persisted = True
            if not bool(getattr(self, "_reservation_event_logged", False)):
                self._record_execution_event(
                    stage="permission",
                    event="RESERVATION_CREATED",
                    reason="intent_owns_reservation",
                    side=evt_side,
                    client_order_id=open_coid,
                )
            enqueue_open_intent(intent, agent=self)
            intent_ok = True
            return
        except asyncio.CancelledError:
            if intent_ok or bool(getattr(self, "_open_intent_persisted", False)):
                try:
                    self._record_execution_event(
                        stage="order",
                        event="CANCELLED_ON_KLINE_AFTER_INTENT",
                        reason="handle_open",
                        side=evt_side,
                        client_order_id=str(getattr(self, "_last_open_client_order_id", "") or ""),
                    )
                except Exception:
                    pass
                return
            try:
                self.trader.abort_open()
            except Exception:
                pass
            try:
                release_open_slot(symbol_upper)
            except Exception:
                pass
            raise
        except Exception as e:
            self._logger.error("[%s] persist/enqueue Intent failed: %s", self.symbol, e)
            try:
                self.trader.abort_open()
            except Exception:
                pass
            try:
                release_open_slot(symbol_upper)
            except Exception:
                pass
            return

    async def _handle_open_after_permit(self, evt: TradeEvent, *, evt_side: str, symbol_upper: str) -> None:
        from engine.live.exec_safety import last_mile_trend_open_blocked

        blocked_lm, why_lm = last_mile_trend_open_blocked(
            side=evt_side,
            engine_source=str(getattr(evt, "engine_source", "") or ""),
            entry_mode=str(getattr(evt, "entry_mode", "") or ""),
            symbol=symbol_upper,
        )
        if blocked_lm:
            self._logger.warning("[%s] BLOCKED last-mile trend gate: %s", self.symbol, why_lm)
            self._record_open_signal(evt, "rejected", why_lm)
            try:
                self.trader.abort_open()
            except Exception:
                pass
            return
        self.state.entry_price = evt.entry_price
        self.state.entry_omega = float(getattr(evt, "omega", 0.0) or getattr(self.trader, "_cur_omega", 0.0) or 0.0)
        # Intent already persisted on the on_kline stack. Do not persist SUBMIT_ATTEMPT here.
        open_coid = str(getattr(self, "_open_intent_coid", "") or getattr(self, "_last_open_client_order_id", "") or "").strip()
        if not open_coid:
            open_coid = self._persist_open_intent(evt, evt_side=evt_side)
        self._open_intent_coid = open_coid

        # TREND opens bypass trader._try_open — seed unconfirmed local pos so
        # abort_open / confirm_open_filled / _manage_position behave like MR.
        try:
            src_seed = str(getattr(evt, "engine_source", "") or "").upper().strip()
            if src_seed == "TREND" and (not self.trader.has_position):
                from engine.trader import Side as _Side
                side_obj = _Side.LONG if str(evt_side).upper() == "LONG" else _Side.SHORT
                self.trader.seed_trend_position(
                    side=side_obj,
                    entry_price=float(getattr(evt, "entry_price", 0.0) or 0.0),
                    stop_loss=float(getattr(evt, "stop_loss", 0.0) or 0.0),
                    risk_distance=float(getattr(evt, "risk_distance", 0.0) or 0.0),
                    entry_price_raw=float(getattr(evt, "entry_price_raw", 0.0) or 0.0),
                    breakout_price=float(getattr(evt, "breakout_price", 0.0) or getattr(evt, "entry_price", 0.0) or 0.0),
                    regime=str(getattr(evt, "regime", "") or ""),
                    confirmed=False,
                    entry_time=time.time(),
                    bar_index=int(getattr(evt, "bar_index", 0) or getattr(self.trader, "_bar_idx", 0) or 0),
                    entry_mode=str(getattr(evt, "entry_mode", "") or ""),
                )
                if str(getattr(evt, "entry_mode", "") or "").upper() == "FAST_PROBE":
                    try:
                        from engine.orthogonal.runtime import mark_probe
                        mark_probe(symbol_upper, True)
                    except Exception:
                        pass
        except Exception as _e:
            EXCEPTION_LOG.record("main.trend_seed_position", _e)

        ok_dir, symbol_bias, _vsc = self._pre_open_direction_gate(evt, evt_side=evt_side, symbol_upper=symbol_upper)
        position_side = self._exchange_position_side(evt_side)
        if not position_side:
            self._logger.warning("[%s] POSITION_MODE_UNKNOWN: skip open", self.symbol)
            try:
                self.trader.abort_open()
            except Exception:
                pass
            return
        if not ok_dir:
            try:
                self.trader.abort_open()
            except Exception:
                pass
            return
        if not await self._phase_exchange_position_guard(evt, evt_side=evt_side):
            return
        if self.dry_run:
            # Paper Trading: 模拟完整开仓生命周期 (不调交易所, 但让 trader 持仓状态推进)
            # 这样后续 bar 的 _manage_position 会正常产生 CLOSE event, PnL 可用 evt.pnl_r
            entry_price = float(getattr(evt, "entry_price", 0.0) or 0.0)
            stop_loss = float(getattr(evt, "stop_loss", 0.0) or 0.0)
            risk_distance = float(getattr(evt, "risk_distance", 0.0) or abs(entry_price - stop_loss) or 0.0)
            risk_pct = float(getattr(evt, "position_risk_pct", 0.05) or 0.05)
            # 模拟 balance (dry_run 默认 $10000, 与 heartbeat 一致)
            sim_balance = 10000.0
            try:
                sim_balance = float(getattr(self.state, "balance", None) and self.state.balance.total_balance or 10000.0)
            except Exception:
                sim_balance = 10000.0
            risk_budget_usd = sim_balance * risk_pct
            # 虚拟 qty = risk_budget / stop_distance (与实盘 sizing 逻辑一致)
            paper_qty = 0.0
            if risk_distance > 1e-12 and risk_budget_usd > 0:
                paper_qty = risk_budget_usd / risk_distance
            self._last_order_qty = float(paper_qty or 0.0)
            self._last_open_client_order_id = f"DRY_OPEN_{self.symbol}_{int(time.time()*1000)}"
            # 确认 trader 持仓已成交 (让 _manage_position 后续正常运行)
            try:
                self.trader.confirm_open_filled(
                    entry_time=time.time(),
                    quantity=float(paper_qty or 1.0),
                )
            except Exception as _e:
                EXCEPTION_LOG.record("main.dry_run_open_confirm", _e)
            # 更新 agent 状态
            self.state.position_open = True
            self.state.entry_price = entry_price
            self.state.entry_omega = float(getattr(evt, "omega", 0.0) or 0.0)
            self._logger.info(
                "[%s] DRY RUN: Opened %s @ %.8f (SL=%.8f, qty=%.4f, risk=$%.2f)",
                self.symbol,
                evt.side,
                entry_price,
                stop_loss,
                paper_qty,
                risk_budget_usd,
            )
            self._record_open_signal(evt, "opened", "DryRun")
            return

        try:
            ctx = await self._phase_open_sizing_and_preflight(evt, evt_side=evt_side)
            if ctx is None:
                return
            res = await self._phase_open_execute_market(evt, evt_side=evt_side, ctx=ctx)
            if res is None:
                return
            order, open_coid = res
            sl_order = await self._phase_open_protective_stop(evt, evt_side=evt_side, ctx=ctx, order=order, open_coid=open_coid)
            if sl_order is None:
                return
            if getattr(sl_order, "error", None):
                return
            await self._phase_open_audit_and_record(evt, evt_side=evt_side, open_coid=open_coid, order=order)

        except Exception as e:
            self._logger.error("[%s] Failed to open position: %s", self.symbol, e)
            try:
                self.state.position_open = False
            except Exception as _e:
                EXCEPTION_LOG.record("main.handle_open_reset_position_open", _e)
            try:
                self._record_open_signal(evt, "rejected", f"OpenFailed:{type(e).__name__}")
            except Exception as _e:
                EXCEPTION_LOG.record("main.handle_open_record_signal", _e)
            try:
                self.trader.abort_open()
            except Exception as _e:
                EXCEPTION_LOG.record("main.handle_open_abort", _e)
            return

    def _resolve_close_qty(self, evt: TradeEvent | None = None, extra: float = 0.0) -> float:
        pos = getattr(self.trader, "_position", None)
        return first_positive_qty(
            extra,
            getattr(self, "_last_open_fill_qty", 0.0),
            getattr(self, "_last_order_qty", 0.0),
            getattr(pos, "position_qty", 0.0) if pos is not None else 0.0,
            getattr(evt, "close_fill_qty", 0.0) if evt is not None else 0.0,
        )

    def _has_recent_close_trade(self, *, within_s: float = 180.0) -> bool:
        if not self.state_writer:
            return False
        now = time.time()
        sym = str(self.symbol or "").upper()
        try:
            for t in reversed(self.state_writer._state.trades):
                if str(getattr(t, "symbol", "") or "").upper() != sym:
                    continue
                if now - float(getattr(t, "closed_at", 0.0) or 0.0) <= within_s:
                    return True
        except Exception:
            return False
        return False

    def _write_local_close_trade(
        self,
        evt: TradeEvent,
        *,
        reason_map: dict[str, str],
        close_coid: str = "",
        order_id: int = 0,
        qty: float = 0.0,
        exit_price: float = 0.0,
        entry_omega: float = 0.0,
        fee_usd: float = 0.0,
    ) -> TradeRecord | None:
        if not self.state_writer:
            return None
        _entry = first_positive_qty(
            getattr(evt, "entry_price", 0.0),
            getattr(self.state, "entry_price", 0.0),
            getattr(self, "_last_open_fill_price", 0.0),
        )
        _exit = first_positive_qty(
            exit_price,
            getattr(evt, "close_price", 0.0),
            getattr(self.state, "last_price", 0.0),
        )
        _qty = first_positive_qty(qty, self._resolve_close_qty(evt))
        _side_val = str(getattr(evt.side, "value", evt.side) or "").upper() if evt.side else ""
        _pnl = compute_pnl_usd(_side_val, _entry, _exit, _qty)
        _open_coid = str(getattr(self, "_last_open_client_order_id", "") or "").strip()
        _close_coid = str(close_coid or getattr(self, "_last_close_client_order_id", "") or "").strip()
        if (not _open_coid) and _close_coid:
            _open_coid = _close_coid
        missing: list[str] = []
        if not _open_coid:
            missing.append("position_lifecycle_id")
            missing.append("open_client_order_id")
        if float(getattr(self, "_last_open_fill_ts", 0.0) or 0.0) <= 0 or float(getattr(self, "_last_open_fill_price", 0.0) or 0.0) <= 0 or _qty <= 0:
            missing.append("open_fill")
        if not _close_coid:
            missing.append("close_client_order_id")
        if _exit <= 0 or _qty <= 0:
            missing.append("close_fill")
        exit_reason_cn = str(getattr(evt, "exit_reason", "") or "").strip() or reason_map.get(evt.event.value, "平仓")
        outcome = "tp" if float(getattr(evt, "pnl_r", 0.0) or 0.0) > 0 or _pnl > 0 else "sl"
        trade = TradeRecord(
            signal_id=_open_coid or f"local_{self.symbol}_{int(time.time() * 1000)}",
            position_lifecycle_id=_open_coid,
            order_id=int(order_id or 0),
            client_order_id=_close_coid,
            open_client_order_id=_open_coid,
            close_client_order_id=_close_coid,
            open_fill_ts=float(getattr(self, "_last_open_fill_ts", 0.0) or 0.0),
            open_fill_price=float(getattr(self, "_last_open_fill_price", 0.0) or 0.0) or _entry,
            open_fill_qty=float(getattr(self, "_last_open_fill_qty", 0.0) or 0.0) or _qty,
            close_fill_ts=time.time(),
            close_fill_price=_exit,
            close_fill_qty=_qty,
            symbol=self.symbol,
            side=_side_val,
            entry_price=_entry,
            exit_price=_exit,
            quantity=_qty,
            pnl_usd=_pnl,
            pnl_r=float(getattr(evt, "pnl_r", 0.0) or 0.0),
            fee_usd=float(fee_usd or 0.0),
            outcome=outcome,
            opened_at=float(getattr(self, "_last_open_ts", 0.0) or 0.0) or time.time() - 3600,
            closed_at=time.time(),
            omega_at_entry=float(getattr(evt, "omega", 0.0) or entry_omega or 0.0),
            signal_type="V5",
            exit_reason_cn=exit_reason_cn,
            invalid_for_parity=bool(missing),
            invalid_reason=_compose_parity_invalid_reason("live_local_fallback", missing),
        )
        self.state_writer.record_trade(trade)
        self.state_writer.flush()
        return trade

    async def _enrich_recent_trade_fee(
        self,
        *,
        order_id: int = 0,
        client_order_id: str = "",
    ) -> float:
        """Pull exchange commission (open+close) onto the latest matching local close row."""
        fee = 0.0
        open_coid = str(getattr(self, "_last_open_client_order_id", "") or "").strip()
        try:
            fee = await _fee_usd_for_roundtrip(
                self.client,
                self.symbol,
                close_order_id=int(order_id or 0),
                close_client_order_id=str(client_order_id or ""),
                open_client_order_id=open_coid,
            )
        except Exception as _e:
            EXCEPTION_LOG.record("main.enrich_trade_fee", _e)
            try:
                fee = await _fee_usd_for_order(
                    self.client,
                    self.symbol,
                    order_id=int(order_id or 0),
                    client_order_id=str(client_order_id or ""),
                )
            except Exception as _e2:
                EXCEPTION_LOG.record("main.enrich_trade_fee_fallback", _e2)
                return 0.0
        if fee <= 0 or not self.state_writer:
            return float(fee or 0.0)
        try:
            oid = int(order_id or 0)
            coid = str(client_order_id or "").strip()
            for t in reversed(self.state_writer._state.trades):
                if str(getattr(t, "symbol", "") or "").upper() != str(self.symbol or "").upper():
                    continue
                if oid > 0 and int(getattr(t, "order_id", 0) or 0) == oid:
                    if float(getattr(t, "fee_usd", 0.0) or 0.0) <= 0:
                        t.fee_usd = float(fee)
                        self.state_writer.flush()
                    return float(fee)
                if coid and str(getattr(t, "client_order_id", "") or "").strip() == coid:
                    if float(getattr(t, "fee_usd", 0.0) or 0.0) <= 0:
                        t.fee_usd = float(fee)
                        self.state_writer.flush()
                    return float(fee)
                # Most recent close for this symbol within 3 minutes
                if time.time() - float(getattr(t, "closed_at", 0.0) or 0.0) <= 180.0:
                    if float(getattr(t, "fee_usd", 0.0) or 0.0) <= 0:
                        t.fee_usd = float(fee)
                        if oid > 0 and int(getattr(t, "order_id", 0) or 0) <= 0:
                            t.order_id = oid
                        self.state_writer.flush()
                    return float(fee)
                break
        except Exception as _e2:
            EXCEPTION_LOG.record("main.enrich_trade_fee_apply", _e2)
        return float(fee or 0.0)
    async def _handle_close(self, evt: TradeEvent) -> None:
        """Handle a close event from V4LiveTrader (V5 logic)."""
        close_side = str(getattr(evt.side, "value", evt.side) or "").upper()
        entry_omega_at_close = float(self.state.entry_omega or 0.0)
        # 注意：live 模式下不再提前把本地标记为已平仓——必须等交易所平仓确认。
        # 平仓单失败/超时时按 UNKNOWN 处理并从交易所自愈对账。
        if self.dry_run:
            self.state.position_open = False
            self.state.unrealized_pnl = 0.0
            self.state.entry_omega = 0.0
        outcome = "tp" if evt.pnl_r > 0 else "sl"
        if outcome == "sl":
            try:
                from engine.live.open_quality import mark_sl_cooldown
                mark_sl_cooldown(self.symbol, side=close_side, reason=str(getattr(evt.event, "value", evt.event) or "sl"))
            except Exception as _e:
                EXCEPTION_LOG.record("handle_close.sl_cooldown", _e)

        # Dry-run has no exchange fill; live writes after the close actually succeeds
        # so we have close_client_order_id / executed qty and never drop a close.
        _exit_reason_map = {
            "CLOSE_MAX_RR": "止盈平仓",
            "CLOSE_TRAIL": "追踪止损",
            "CLOSE_STOP": "止损平仓",
            "CLOSE_GHOST_GUARD": "GHOST_GUARD",
            "CLOSE_HERMES_STOPLOSS": "hermes_stoploss",
            "CLOSE_HERMES_TAKEPROFIT": "hermes_takeprofit",
            "CLOSE_TIMEOUT": "超时平仓",
            "CLOSE_BTC_REVERSAL": "BTC市场急反",
            "CLOSE_BTC_DIR_REVERSAL": "BTC中短反转",
            "CLOSE_TURN_FOLLOW": "转向平仓",
            "CLOSE_LOGIC_KILL": "逻辑失效止损",
            "CLOSE_TIME_DECAY": "平庸单清理",
            "CLOSE_DRAWDOWN_TP": "回撤止盈",
        }
        if self.dry_run:
            self._write_local_close_trade(
                evt,
                reason_map=_exit_reason_map,
                entry_omega=entry_omega_at_close,
            )
            self._logger.info(
                "[%s] DRY RUN: Would close (reason=%s, R=%.2f)",
                self.symbol,
                evt.event.value,
                evt.pnl_r,
            )
            return

        _close_life = ""
        _close_facts = None
        try:
            self._logger.info(
                "[%s] LIVE: Closing position (reason=%s entry=%.8f close=%.8f stop=%.8f best_r=%.4f risk=%.8f hold_bars=%s)",
                self.symbol,
                evt.event.value,
                float(getattr(evt, "entry_price", 0.0) or 0.0),
                float(getattr(evt, "close_price", 0.0) or 0.0),
                float(getattr(evt, "stop_loss", 0.0) or 0.0),
                float(getattr(evt, "best_r", 0.0) or 0.0),
                float(getattr(evt, "risk_distance", 0.0) or 0.0),
                getattr(evt, "hold_bars", "-"),
            )
            try:
                self._pending_strategy_close_event = str(getattr(evt.event, "value", evt.event) or "")
            except Exception:
                self._pending_strategy_close_event = ""
            # Leave the resting stop in place until the close is confirmed flat.
            # Cancelling first is how an unconfirmed close becomes a naked position.
            close_coid = self._make_client_order_id("C")
            try:
                from engine.position_continuity.shadow import bind_exit_request_order

                bind_exit_request_order(
                    exit_request_id=str(
                        getattr(evt, "continuity_exit_request_id", "") or ""
                    ),
                    symbol=self.symbol,
                    side=close_side,
                    client_order_id=close_coid,
                    position_lifecycle_id=str(
                        getattr(self, "_last_open_client_order_id", "") or ""
                    ),
                    quantity=float(getattr(self, "_last_open_fill_qty", 0.0) or 0.0),
                )
            except Exception as _e:
                # 审计采集失败不得阻塞原有退出路径。
                EXCEPTION_LOG.record("handle_close.bind_continuity_exit_order", _e)
            sent = await self._guarded_close(
                side=close_side, reason=str(getattr(evt.event, "value", evt.event) or "CLOSE"), coid=close_coid
            )
            close_coid = sent.coid
            if sent.status in {"DEDUPED", "REFUSED"}:
                result = None
                close_error = f"EXIT_{sent.status}:{sent.why}"
            else:
                result = await self._reconcile_close_order_result(
                    sent.result, close_coid=close_coid, position_side_label=close_side
                )
                close_error = (
                    str(getattr(result, "error", "") or "")
                    if result is not None
                    else "NO_EXCHANGE_POSITION_OR_ACK"
                )
            from engine.live.exec_safety import flatten_if_exchange_flat
            from engine.live.hold_trail_skip import lifecycle_id_of

            def _positive(value: Any) -> float:
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    return 0.0
                if number != number or number in {float("inf"), float("-inf")} or number <= 0:
                    return 0.0
                return number

            _event_life = str(getattr(evt, "position_lifecycle_id", "") or "").strip()
            _close_life = _event_life
            _close_qty = _positive(getattr(evt, "position_qty", None))
            _close_entry = _positive(getattr(evt, "entry_price", None))
            _close_risk = _positive(getattr(evt, "risk_distance", None))
            _side_obj = getattr(evt, "side", "")
            _close_side = str(getattr(_side_obj, "value", _side_obj) or close_side or "")
            _audit_req = str(getattr(evt, "audit_exit_request_id", "") or "").strip()
            try:
                _pos_life = getattr(self.trader, "_position", None)
                if _pos_life is not None:
                    _pos_id = lifecycle_id_of(_pos_life)
                    if not _event_life:
                        _close_life = _pos_id
                    if _pos_id and _pos_id == _close_life:
                        if _close_qty <= 0 and _positive(getattr(_pos_life, "position_qty", None)):
                            _close_qty = _positive(getattr(_pos_life, "position_qty", None))
                        if _close_entry <= 0 and _positive(getattr(_pos_life, "entry_price", None)):
                            _close_entry = _positive(getattr(_pos_life, "entry_price", None))
                        if _close_risk <= 0 and _positive(getattr(_pos_life, "risk_distance", None)):
                            _close_risk = _positive(getattr(_pos_life, "risk_distance", None))
                        if not _close_side:
                            _side_obj = getattr(_pos_life, "side", "")
                            _close_side = str(getattr(_side_obj, "value", _side_obj) or "")
            except Exception:
                pass
            if not _close_life and not _event_life:
                _close_life = str(getattr(self, "_last_open_client_order_id", "") or "")
            _attached = None
            try:
                from engine.exit_audit import exit_auditor

                _attached = exit_auditor.attach_exchange_order(
                    _close_life,
                    _audit_req,
                    str(close_coid or ""),
                )
            except Exception:
                _attached = None

            flat, flat_why = await flatten_if_exchange_flat(self.client, self, self.symbol)
            if not flat:
                _kept_partial = False
                try:
                    from engine.exit_audit import exit_auditor
                    from engine.live.hold_trail_skip import close_fill_attribution

                    _open_facts = close_fill_attribution(
                        str(getattr(sent, "status", "") or ""),
                        result,
                        request_client_order_id=str(close_coid or ""),
                        held_qty=_close_qty,
                    )
                    _open_verdict = str(_open_facts.get("verdict") or "")
                    _open_qty = float(_open_facts.get("fill_qty") or 0.0)
                    _open_avg = _open_facts.get("avg_price")
                    if _open_verdict in {"partial", "attributed"} and _open_qty > 0 and _open_avg:
                        exit_auditor.confirm_exit(
                            str(self.symbol or "").replace("USDT", ""),
                            exit_price=float(_open_avg),
                            position_lifecycle_id=_close_life,
                            exit_request_id=_audit_req,
                            entry_price=_close_entry,
                            risk_distance=_close_risk,
                            side=_close_side,
                            fill_qty=_open_qty,
                            client_order_id=str(_open_facts.get("client_order_id") or ""),
                            order_id=int(_open_facts.get("order_id") or 0),
                            fill_id=str(getattr(result, "fill_id", "") or ""),
                            symbol=str(self.symbol or ""),
                        )
                        _kept_partial = True
                except Exception as _e:
                    EXCEPTION_LOG.record("handle_close.partial_while_open", _e)
                if _kept_partial:
                    self._logger.info(
                        "[%s] Partial fill booked; remainder stays open (%s)",
                        self.symbol,
                        flat_why,
                    )
                    return
                close_error = close_error or str(flat_why or "CLOSE_NOT_FLAT")
                if str(flat_why or "") == "CLOSE_POS_UNKNOWN":
                    self._close_pos_unknown = True
                self._logger.error(
                    "[%s] Close not confirmed: %s why=%s",
                    self.symbol,
                    close_error,
                    flat_why,
                )
                # 平仓结果 UNKNOWN：作废暂存的审计记录，本地状态以交易所为准自愈。
                try:
                    from engine.exit_audit import exit_auditor
                    exit_auditor.void_exit(
                        str(self.symbol or "").replace("USDT", ""),
                        reason=f"close_order_failed:{close_error}"[:200],
                        position_lifecycle_id=_close_life,
                        exit_request_id=_audit_req,
                    )
                    from engine.live.hold_trail_skip import note_hold_trail_void

                    note_hold_trail_void(
                        self.trader,
                        lifecycle_id=_close_life,
                        exit_reason=f"close_order_failed:{close_error}"[:200],
                    )
                except Exception as _e:
                    EXCEPTION_LOG.record("handle_close.void_exit", _e)
                try:
                    from engine.position_continuity.shadow import record_exit_execution

                    record_exit_execution(
                        symbol=self.symbol,
                        side=close_side,
                        status="NOT_FILLED",
                        execution_source="ACTIVE_EXIT_ORDER",
                        exit_request_id=str(
                            getattr(evt, "continuity_exit_request_id", "") or ""
                        ),
                        order_id=int(getattr(result, "order_id", 0) or 0),
                        client_order_id=str(
                            getattr(result, "client_order_id", "") or close_coid
                        ),
                        original_exit_reason=str(
                            getattr(evt.event, "value", evt.event) or ""
                        ),
                    )
                except Exception as _e:
                    EXCEPTION_LOG.record("handle_close.continuity_not_filled", _e)
                try:
                    self._record_execution_event(
                        stage="close",
                        event="CLOSE_ORDER_UNKNOWN",
                        reason=f"close not confirmed; reconciling from exchange|err={close_error}"[:400],
                        side=close_side,
                        client_order_id=str(close_coid or ""),
                        position_lifecycle_id=str(getattr(self, "_last_open_client_order_id", "") or "").strip(),
                    )
                except Exception as _e:
                    EXCEPTION_LOG.record("handle_close.unknown_event", _e)
                try:
                    await self.sync_position_from_exchange()
                except Exception as _e:
                    EXCEPTION_LOG.record("handle_close.self_heal_sync", _e)
            else:
                self._close_pos_unknown = False
                self._logger.info("[%s] Position closed successfully", self.symbol)
                try:
                    await self._cancel_orders(context="CLOSE", scope="protective_only")
                except Exception as _e:
                    EXCEPTION_LOG.record("main.handle_close_cancel_protective", _e)
                try:
                    self._pending_strategy_close_event = ""
                except Exception:
                    pass
                try:
                    from engine.orthogonal.runtime import mark_probe
                    mark_probe(str(self.symbol or ""), False)
                except Exception:
                    pass
                # 交易所已确认平仓：本地才置空仓，并确认暂存的审计/学习记录
                self.state.position_open = False
                self.state.unrealized_pnl = 0.0
                self.state.entry_omega = 0.0
                try:
                    self._last_close_fill_ts = time.time()
                except Exception:
                    self._last_close_fill_ts = 0.0
                self._clear_open_fill_mark()
                try:
                    if self.state_writer and getattr(self.state_writer, "_state", None) is not None:
                        getattr(self.state_writer._state, "exchange_positions", {}).pop(self.symbol, None)
                except Exception as _e:
                    EXCEPTION_LOG.record("handle_close.evict_cache", _e)
                _close_facts = None
                try:
                    from engine.exit_audit import exit_auditor
                    from engine.live.hold_trail_skip import (
                        close_fill_attribution,
                        note_hold_trail_fill,
                        note_hold_trail_unattributed,
                        note_hold_trail_verified,
                    )

                    _close_facts = close_fill_attribution(
                        str(getattr(sent, "status", "") or ""),
                        result,
                        request_client_order_id=str(close_coid or ""),
                        held_qty=_close_qty,
                    )
                    verdict = str(_close_facts.get("verdict") or "unattributed")
                    held = float(_close_qty or 0.0)
                    filled_qty = float(_close_facts.get("fill_qty") or 0.0)
                    covers = bool(_close_facts.get("covers_position"))
                    if verdict == "attributed" and covers and _attached is None:
                        verdict = "identity_unknown"
                    if verdict == "attributed" and covers:
                        avg = _close_facts.get("avg_price")
                        note_hold_trail_fill(
                            self.trader,
                            lifecycle_id=_close_life,
                            exit_reason="strategy_exit",
                            pnl_r=None,
                            order_id=int(_close_facts.get("order_id") or 0),
                            client_order_id=str(_close_facts.get("client_order_id") or ""),
                            fill_qty=filled_qty,
                            avg_price=float(avg),
                            attribution_source="strategy_exit",
                            fill_scope="full",
                        )
                        confirmed = exit_auditor.confirm_exit(
                            str(self.symbol or "").replace("USDT", ""),
                            exit_price=float(avg),
                            position_lifecycle_id=_close_life,
                            exit_request_id=_audit_req,
                            entry_price=_close_entry,
                            risk_distance=_close_risk,
                            side=_close_side,
                            fill_qty=filled_qty,
                            client_order_id=str(close_coid or ""),
                            order_id=int(_close_facts.get("order_id") or 0),
                            fill_id=str(getattr(result, "fill_id", "") or ""),
                            symbol=str(self.symbol or ""),
                        )
                        if confirmed is not None and getattr(confirmed, "realized_r", None) is not None:
                            note_hold_trail_verified(
                                self.trader,
                                lifecycle_id=_close_life,
                                exit_reason=str(getattr(confirmed, "exit_reason", "") or "verified"),
                                pnl_r=float(confirmed.realized_r),
                                order_id=int(_close_facts.get("order_id") or 0),
                                client_order_id=str(_close_facts.get("client_order_id") or ""),
                                fill_qty=filled_qty,
                                avg_price=float(avg),
                                attribution_source="strategy_exit",
                                strategy_estimated_r=getattr(confirmed, "strategy_estimated_r", None),
                                price_move_r=getattr(confirmed, "price_move_r", None),
                                lifecycle_realized_r=getattr(confirmed, "lifecycle_realized_r", None),
                            )
                        else:
                            confirmed = None
                    elif verdict == "overfill":
                        avg = _close_facts.get("avg_price")
                        note_hold_trail_fill(
                            self.trader,
                            lifecycle_id=_close_life,
                            exit_reason="strategy_exit",
                            pnl_r=None,
                            order_id=int(_close_facts.get("order_id") or 0),
                            client_order_id=str(_close_facts.get("client_order_id") or ""),
                            fill_qty=filled_qty,
                            avg_price=float(avg) if avg else None,
                            attribution_source="strategy_exit",
                            fill_scope="overfill",
                            remainder_attribution="UNKNOWN",
                        )
                        note_hold_trail_unattributed(
                            self.trader,
                            lifecycle_id=_close_life,
                            exit_reason="OVERFILL",
                            attribution_source="unknown",
                            stage="OVERFILL",
                        )
                        exit_auditor.void_exit(
                            str(self.symbol or "").replace("USDT", ""),
                            reason="OVERFILL",
                            position_lifecycle_id=_close_life,
                            exit_request_id=_audit_req,
                        )
                        confirmed = None
                    elif verdict == "quantity_unknown":
                        note_hold_trail_unattributed(
                            self.trader,
                            lifecycle_id=_close_life,
                            exit_reason="QUANTITY_UNKNOWN",
                            attribution_source="unknown",
                            stage="QUANTITY_UNKNOWN",
                        )
                        exit_auditor.void_exit(
                            str(self.symbol or "").replace("USDT", ""),
                            reason="QUANTITY_UNKNOWN",
                            position_lifecycle_id=_close_life,
                            exit_request_id=_audit_req,
                        )
                        confirmed = None
                    elif verdict == "identity_unknown":
                        note_hold_trail_unattributed(
                            self.trader,
                            lifecycle_id=_close_life,
                            exit_reason="IDENTITY_UNKNOWN",
                            attribution_source="unknown",
                            stage="IDENTITY_UNKNOWN",
                        )
                        confirmed = None
                    elif verdict == "partial":
                        avg = _close_facts.get("avg_price")
                        note_hold_trail_fill(
                            self.trader,
                            lifecycle_id=_close_life,
                            exit_reason="strategy_exit",
                            pnl_r=None,
                            order_id=int(_close_facts.get("order_id") or 0),
                            client_order_id=str(_close_facts.get("client_order_id") or ""),
                            fill_qty=filled_qty,
                            avg_price=float(avg) if avg else None,
                            attribution_source="strategy_exit",
                            fill_scope="partial",
                            remainder_attribution="UNKNOWN",
                        )
                        note_hold_trail_unattributed(
                            self.trader,
                            lifecycle_id=_close_life,
                            exit_reason="REMAINDER_UNKNOWN",
                            attribution_source="unknown",
                            stage="REMAINDER_UNKNOWN",
                        )
                        exit_auditor.confirm_exit(
                            str(self.symbol or "").replace("USDT", ""),
                            exit_price=float(avg) if avg else 0.0,
                            position_lifecycle_id=_close_life,
                            exit_request_id=_audit_req,
                            entry_price=_close_entry,
                            risk_distance=_close_risk,
                            side=_close_side,
                            fill_qty=filled_qty,
                            client_order_id=str(close_coid or ""),
                            order_id=int(_close_facts.get("order_id") or 0),
                            fill_id=str(getattr(result, "fill_id", "") or ""),
                            symbol=str(self.symbol or ""),
                        )
                        confirmed = None
                    else:
                        stage = {
                            "price_unverified": "PRICE_UNVERIFIED",
                            "order_mismatch": "ORDER_MISMATCH",
                        }.get(verdict, "FLAT_UNATTRIBUTED")
                        note_hold_trail_unattributed(
                            self.trader,
                            lifecycle_id=_close_life,
                            exit_reason=f"{stage}:{close_error}"[:200],
                            attribution_source="unknown",
                            stage=stage,
                        )
                        exit_auditor.void_exit(
                            str(self.symbol or "").replace("USDT", ""),
                            reason=stage,
                            position_lifecycle_id=_close_life,
                            exit_request_id=_audit_req,
                        )
                        confirmed = None
                    _close_facts["verdict"] = verdict
                    _close_facts["strategy_attributed"] = confirmed is not None
                    _close_facts["exchange_filled"] = str(_close_facts.get("qty_relation") or "") in {
                        "match", "partial", "overfill",
                    }
                    if confirmed is not None:
                        from engine.learning_loop import learning_loop as _ll
                        import math as _math
                        _omega = float(confirmed.omega or 0.0)
                        if _math.isnan(_omega):
                            _omega = 0.0
                        _ll.on_trade_result(
                            coin=str(confirmed.coin),
                            pnl_r=float(confirmed.realized_r),
                            exit_reason=str(confirmed.exit_reason),
                            omega=_omega,
                            omega_low=float(getattr(self.trader, "omega_low", 0.0) or 0.0),
                            edge_thr=float(getattr(self.trader, "edge_thr", 0.0) or 0.0),
                            source="live",
                        )
                except Exception as _e:
                    EXCEPTION_LOG.record("handle_close.confirm_exit", _e)
                if LIVE_ENABLE_GRM:
                    try:
                        get_global_risk_manager().remove_position(str(self.symbol).upper())
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.handle_close_grm_remove", _e)
                self._last_close_order_id = int(getattr(result, "order_id", 0) or 0) if result else 0
                self._last_close_client_order_id = str(getattr(result, "client_order_id", "") or close_coid)
                try:
                    from engine.position_continuity.shadow import record_exit_execution

                    _facts = _close_facts if isinstance(_close_facts, dict) else {}
                    _strategy_owned = bool(_facts.get("strategy_attributed"))
                    _exchange_filled = bool(_facts.get("exchange_filled"))
                    if _strategy_owned:
                        _cont_status, _cont_source = "FILLED", "ACTIVE_EXIT_ORDER"
                    elif _exchange_filled:
                        _cont_status, _cont_source = "EXCHANGE_FILL_UNATTRIBUTED", "UNKNOWN"
                    else:
                        _cont_status, _cont_source = "FLAT_UNATTRIBUTED", "UNKNOWN"
                    record_exit_execution(
                        symbol=self.symbol,
                        side=close_side,
                        status=_cont_status,
                        execution_source=_cont_source,
                        exit_request_id=str(
                            getattr(evt, "continuity_exit_request_id", "") or ""
                        ),
                        order_id=self._last_close_order_id if _exchange_filled else 0,
                        client_order_id=self._last_close_client_order_id if _exchange_filled else "",
                        fill_price=float(_facts.get("avg_price") or 0.0) if _exchange_filled else 0.0,
                        fill_qty=float(_facts.get("fill_qty") or 0.0) if _exchange_filled else 0.0,
                        original_exit_reason=str(
                            getattr(evt.event, "value", evt.event) or ""
                        ),
                    )
                except Exception as _e:
                    EXCEPTION_LOG.record("handle_close.continuity_filled", _e)
                src0 = str(getattr(evt, "instruction_source", "") or "").strip()
                audit_id = str(getattr(evt, "audit_id", "") or "").strip()
                audit_reason = str(getattr(evt, "audit_reason", "") or "").strip()
                exit_reason = str(getattr(evt, "exit_reason", "") or "").strip()
                strategy_version = str(getattr(evt, "strategy_version", "") or "").strip()
                close_reason = str(evt.event.value)
                if src0:
                    close_reason = f"{close_reason}|src={src0}"
                if audit_id:
                    close_reason = f"{close_reason}|audit_id={audit_id}"
                if audit_reason:
                    close_reason = f"{close_reason}|audit_reason={audit_reason}"
                exit_reason_cn_payload = exit_reason or _exit_reason_map.get(evt.event.value, "平仓")
                self._record_execution_event(
                    stage="close",
                    event="POSITION_CLOSED",
                    reason=close_reason,
                    side=close_side,
                    client_order_id=self._last_close_client_order_id,
                    order_id=self._last_close_order_id,
                    position_lifecycle_id=str(getattr(self, "_last_open_client_order_id", "") or "").strip(),
                    payload={
                        "event_type": str(evt.event.value),
                        "exit_reason": exit_reason,
                        "strategy_version": strategy_version,
                        "exit_reason_cn": exit_reason_cn_payload,
                        "instruction_source": src0,
                        "audit_id": audit_id,
                    },
                )
                if audit_id and str(src0).strip().lower() in {"hermes_stoploss", "hermes_takeprofit"}:
                    self._record_execution_event(
                        stage="hermes",
                        event="STOP_EXIT" if str(src0).strip().lower() == "hermes_stoploss" else "TP_EXIT",
                        reason=f"audit_id={audit_id}|reason={close_reason}",
                        side=close_side,
                        client_order_id=self._last_close_client_order_id,
                        order_id=self._last_close_order_id,
                        position_lifecycle_id=str(getattr(self, "_last_open_client_order_id", "") or "").strip(),
                    )
                try:
                    cancel_all_after_close = str(os.environ.get("V5_CANCEL_ALL_ORDERS_AFTER_CLOSE", "1") or "1").strip().lower() in {"1", "true", "yes", "y", "on"}
                    if cancel_all_after_close:
                        await self._cancel_orders(context="POST_CLOSE_CANCEL_ALL", scope="all")
                        try:
                            await asyncio.sleep(0.2)
                            await self._cancel_orders(context="POST_CLOSE_CANCEL_ALL_2", scope="all")
                        except Exception as _e:
                            EXCEPTION_LOG.record("main.handle_close_cancel_all_2", _e)
                        self._record_execution_event(
                            stage="order",
                            event="CANCEL_ALL_AFTER_CLOSE",
                            reason="ok",
                            side=close_side,
                        )
                except Exception as e:
                    self._logger.warning("[%s] cancel all orders after close failed: %s", self.symbol, e)
                    try:
                        self._record_execution_event(
                            stage="order",
                            event="CANCEL_ALL_AFTER_CLOSE_FAILED",
                            reason=str(e),
                            side=close_side,
                        )
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.handle_close_post_close", _e)
                if self.state_writer:
                    try:
                        await asyncio.sleep(1.5)
                        lookback_s = float(os.environ.get("TRADE_SYNC_LOOKBACK_SEC", "3600") or 3600)
                        now_ts = time.time()
                        start_ts = max(float(self.state_writer._state.system_start_time or 0.0), now_ts - lookback_s)
                        added = await _backfill_trade_history_from_exchange(
                            self.state_writer,
                            self.client,
                            [self.symbol],
                            start_ts,
                        )
                        if added > 0:
                            reason_cn = _exit_reason_map.get(evt.event.value, "平仓")
                            for t in reversed(self.state_writer._state.trades):
                                if t.symbol != self.symbol:
                                    continue
                                if float(t.closed_at or 0.0) < now_ts - 120:
                                    break
                                prev_reason = str(getattr(t, "exit_reason_cn", "") or "").strip()
                                if (not prev_reason) or prev_reason in {"历史补账", "断线同步", "交易所平仓", "交易所侧平仓同步"}:
                                    t.exit_reason_cn = reason_cn
                                # Promote wallet-matched sync closes into displayable strategy-linked rows
                                stype = str(getattr(t, "signal_type", "") or "").upper()
                                if stype.startswith("V5_SYNC") and int(getattr(t, "order_id", 0) or 0) > 0:
                                    t.signal_type = "V5"
                                    t.invalid_for_parity = False
                                    t.invalid_reason = ""
                                if getattr(t, "open_client_order_id", "") in (None, ""):
                                    if str(getattr(self, "_last_open_client_order_id", "") or "").strip():
                                        t.open_client_order_id = str(getattr(self, "_last_open_client_order_id", "") or "")
                                if getattr(t, "open_client_order_id", "") in (None, ""):
                                    if str(getattr(t, "close_client_order_id", "") or "").strip():
                                        t.open_client_order_id = str(getattr(t, "close_client_order_id", "") or "")
                                if getattr(t, "close_client_order_id", "") in (None, ""):
                                    if str(getattr(self, "_last_close_client_order_id", "") or "").strip():
                                        t.close_client_order_id = str(getattr(self, "_last_close_client_order_id", "") or "")
                                if float(getattr(t, "open_fill_ts", 0.0) or 0.0) <= 0:
                                    if float(getattr(self, "_last_open_fill_ts", 0.0) or 0.0) > 0:
                                        t.open_fill_ts = float(getattr(self, "_last_open_fill_ts", 0.0) or 0.0)
                                        t.open_fill_price = float(getattr(self, "_last_open_fill_price", 0.0) or 0.0)
                                        t.open_fill_qty = float(getattr(self, "_last_open_fill_qty", 0.0) or 0.0)
                                if float(getattr(t, "close_fill_ts", 0.0) or 0.0) <= 0:
                                    if float(getattr(t, "closed_at", 0.0) or 0.0) > 0:
                                        t.close_fill_ts = float(getattr(t, "closed_at", 0.0) or 0.0)
                                        t.close_fill_price = float(getattr(t, "exit_price", 0.0) or 0.0)
                                        t.close_fill_qty = abs(float(getattr(t, "quantity", 0.0) or 0.0))
                                if getattr(t, "position_lifecycle_id", "") in (None, ""):
                                    if str(getattr(t, "open_client_order_id", "") or "").strip():
                                        t.position_lifecycle_id = str(getattr(t, "open_client_order_id", "") or "")
                                if getattr(t, "signal_id", "") in (None, ""):
                                    _sig_seed = str(getattr(t, "position_lifecycle_id", "") or getattr(t, "open_client_order_id", "") or getattr(t, "close_client_order_id", "") or "")
                                    if _sig_seed:
                                        t.signal_id = _sig_seed
                                missing: list[str] = []
                                if not str(getattr(t, "signal_id", "") or "").strip():
                                    missing.append("signal_id")
                                if not str(getattr(t, "position_lifecycle_id", "") or "").strip():
                                    missing.append("position_lifecycle_id")
                                if not str(getattr(t, "open_client_order_id", "") or "").strip():
                                    missing.append("open_client_order_id")
                                if not str(getattr(t, "close_client_order_id", "") or "").strip():
                                    missing.append("close_client_order_id")
                                if float(getattr(t, "open_fill_ts", 0.0) or 0.0) <= 0 or float(getattr(t, "open_fill_price", 0.0) or 0.0) <= 0 or float(getattr(t, "open_fill_qty", 0.0) or 0.0) <= 0:
                                    missing.append("open_fill")
                                if float(getattr(t, "close_fill_ts", 0.0) or 0.0) <= 0 or float(getattr(t, "close_fill_price", 0.0) or 0.0) <= 0 or float(getattr(t, "close_fill_qty", 0.0) or 0.0) <= 0:
                                    missing.append("close_fill")
                                t.invalid_for_parity = bool(missing)
                                existing_reason = str(getattr(t, "invalid_reason", "") or "").strip()
                                reason_prefix = existing_reason or str(getattr(t, "signal_type", "") or "").strip().lower()
                                t.invalid_reason = _compose_parity_invalid_reason(reason_prefix, missing)
                            self.state_writer.flush()
                            self._logger.info("[%s] Trade sync after close: %d trades added", self.symbol, added)
                    except Exception as e:
                        self._logger.warning("[%s] Trade sync after close failed: %s", self.symbol, e)
                    if not self._has_recent_close_trade():
                        close_qty = self._resolve_close_qty(
                            evt,
                            extra=float(getattr(result, "executed_qty", 0.0) or 0.0) if result else 0.0,
                        )
                        close_px = first_positive_qty(
                            getattr(result, "avg_price", 0.0) if result else 0.0,
                            getattr(evt, "close_price", 0.0),
                            getattr(self.state, "last_price", 0.0),
                        )
                        self._write_local_close_trade(
                            evt,
                            reason_map=_exit_reason_map,
                            close_coid=str(getattr(self, "_last_close_client_order_id", "") or ""),
                            order_id=int(getattr(self, "_last_close_order_id", 0) or 0),
                            qty=close_qty,
                            exit_price=close_px,
                            entry_omega=entry_omega_at_close,
                        )
                        self._logger.info(
                            "[%s] Local close trade recorded after exchange close qty=%.6f pnl fallback",
                            self.symbol,
                            close_qty,
                        )
                    try:
                        await self._enrich_recent_trade_fee(
                            order_id=int(getattr(self, "_last_close_order_id", 0) or 0),
                            client_order_id=str(getattr(self, "_last_close_client_order_id", "") or ""),
                        )
                    except Exception as _e_fee:
                        EXCEPTION_LOG.record("main.handle_close_enrich_fee", _e_fee)
                await self._cleanup_residual_protective_orders(context=evt.event.value, expect_position_open=False)

                await self._sync_dashboard_state_after_trade("close_fill")
        except Exception as e:
            self._logger.error("[%s] Failed to close position: %s", self.symbol, e)
            try:
                from engine.exit_audit import exit_auditor
                exit_auditor.void_exit(
                    str(self.symbol or "").replace("USDT", ""),
                    reason=f"close_exception:{e}"[:200],
                    position_lifecycle_id=_close_life,
                    exit_request_id=str(getattr(evt, "audit_exit_request_id", "") or ""),
                )
                try:
                    from engine.live.hold_trail_skip import note_hold_trail_void

                    note_hold_trail_void(
                        self.trader,
                        lifecycle_id=_close_life or str(getattr(self, "_last_open_client_order_id", "") or ""),
                        exit_reason=f"close_exception:{e}"[:200],
                    )
                except Exception:
                    pass
            except Exception as _e:
                EXCEPTION_LOG.record("handle_close.void_exit_on_exception", _e)

    async def _handle_harvest_reduce(self, evt: TradeEvent) -> None:
        """Handle CLOSE_MAX_RR: reduce 80% of position, keep 20% with locked stop."""
        HARVEST_RATIO = float(getattr(evt, "close_ratio", 0.80) or 0.80)
        # TradeEvent.close_ratio defaults to 1.0; treat missing/full as harvest 80%.
        if HARVEST_RATIO >= 0.999:
            HARVEST_RATIO = 0.80
        HARVEST_RATIO = max(0.0, min(1.0, HARVEST_RATIO))
        self._logger.warning(
            "[%s] HARVEST: MAX_RR reached (best_r=%.2f), reducing %.0f%% of position",
            self.symbol, float(getattr(evt, "best_r", 0.0) or 0.0), HARVEST_RATIO * 100,
        )

        if self.dry_run:
            self._logger.info(
                "[%s] DRY RUN: Would harvest reduce %.0f%% (reason=%s, R=%.2f)",
                self.symbol, HARVEST_RATIO * 100, evt.event.value, evt.pnl_r,
            )
            return

        try:
            # The resting stops stay until the remainder's stop is acknowledged.
            kept_stops = await self._protective_snapshot_or_none("HARVEST_MAX_RR")
            pre_pos = await self.client.get_position(self.symbol)
            pre_amt = float(pre_pos.get("positionAmt", 0) or 0.0) if pre_pos else 0.0
            pre_qty = abs(pre_amt)
            rid = self._make_client_order_id("R")
            sent = await self._guarded_close(
                side=("LONG" if pre_amt > 0 else "SHORT") if pre_amt else _evt_side_value(evt),
                reason="HARVEST_MAX_RR",
                coid=rid,
                ratio=HARVEST_RATIO,
            )
            if sent.status in {"DEDUPED", "REFUSED"}:
                self._logger.warning("[%s] Harvest reduce not sent: %s", self.symbol, sent.why)
                return
            rid = sent.coid
            order = await self._reconcile_reduce_order_result(
                sent.result,
                reduce_coid=rid,
                pre_qty_abs=pre_qty,
                reduce_ratio=HARVEST_RATIO,
                context_tag="HARVEST_MAX_RR",
            )
            if order and order.error:
                self._logger.error("[%s] Harvest reduce failed: %s", self.symbol, order.error)
                return
            try:
                from engine.exit_audit import exit_auditor

                _reduce_life = str(getattr(evt, "position_lifecycle_id", "") or "").strip()
                _reduce_req = str(getattr(evt, "audit_exit_request_id", "") or "").strip()
                _reduce_qty = float(getattr(order, "executed_qty", 0.0) or 0.0)
                _reduce_px = float(getattr(order, "avg_price", 0.0) or 0.0)
                _request_coid = str(rid or "").strip()
                _receipt_coid = str(getattr(order, "client_order_id", "") or "").strip()
                if (
                    _reduce_life and _reduce_req and _reduce_qty > 0 and _reduce_px > 0
                    and _request_coid and _receipt_coid == _request_coid
                ):
                    exit_auditor.attach_exchange_order(_reduce_life, _reduce_req, _request_coid)
                    exit_auditor.confirm_exit(
                        str(self.symbol or "").replace("USDT", ""),
                        exit_price=_reduce_px,
                        position_lifecycle_id=_reduce_life,
                        exit_request_id=_reduce_req,
                        entry_price=float(getattr(evt, "entry_price", 0.0) or 0.0),
                        risk_distance=float(getattr(evt, "risk_distance", 0.0) or 0.0),
                        side=_evt_side_value(evt),
                        fill_qty=_reduce_qty,
                        client_order_id=_receipt_coid,
                        order_id=int(getattr(order, "order_id", 0) or 0),
                        fill_id=str(getattr(order, "fill_id", "") or ""),
                        symbol=str(self.symbol or ""),
                    )
            except Exception as _e:
                EXCEPTION_LOG.record("handle_harvest.confirm_exit", _e)

            # Record trade via exchange backfill
            if self.state_writer:
                try:
                    await asyncio.sleep(1.5)
                    lookback_s = float(os.environ.get("TRADE_SYNC_LOOKBACK_SEC", "3600") or 3600)
                    now_ts = time.time()
                    start_ts = max(float(self.state_writer._state.system_start_time or 0.0), now_ts - lookback_s)
                    added = await _backfill_trade_history_from_exchange(
                        self.state_writer, self.client, [self.symbol], start_ts,
                    )
                    if added > 0:
                        for t in reversed(self.state_writer._state.trades):
                            if t.symbol != self.symbol:
                                continue
                            if float(t.closed_at or 0.0) < now_ts - 120:
                                break
                            if not str(getattr(t, "exit_reason_cn", "") or "").strip() or str(getattr(t, "exit_reason_cn", "") or "") == "历史补账":
                                t.exit_reason_cn = f"MAX_RR减仓{HARVEST_RATIO * 100:.0f}%"
                            if getattr(t, "open_client_order_id", "") in (None, ""):
                                if str(getattr(self, "_last_open_client_order_id", "") or "").strip():
                                    t.open_client_order_id = str(getattr(self, "_last_open_client_order_id", "") or "")
                        self.state_writer.flush()
                except Exception as e:
                    self._logger.warning("[%s] Harvest trade sync failed: %s", self.symbol, e)

            # Update stop-loss for remaining position
            pos = await self.client.get_position(self.symbol)
            amt = float(pos.get("positionAmt", 0.0) or 0.0) if pos else 0.0
            if abs(amt) > 1e-12:
                logical = "LONG" if amt > 0 else "SHORT"
                position_side = self._exchange_position_side(logical)
                if not position_side:
                    self._logger.warning("[%s] POSITION_MODE_UNKNOWN: skip harvest SL", self.symbol)
                    return
                sl_side = "SELL" if amt > 0 else "BUY"
                # Use the stop_loss from the event (already set by trader engine to max_rr - 1.0R)
                stop_price = float(getattr(evt, "stop_loss", 0.0) or 0.0)
                if stop_price > 0:
                    try:
                        h_sl_coid = ""
                        try:
                            h_sl_coid = self._make_client_order_id("S")
                        except Exception:
                            h_sl_coid = ""
                        sl_order = await self.client.place_stop_market_order(
                            symbol=self.symbol,
                            side=sl_side,
                            quantity=abs(amt),
                            stop_price=stop_price,
                            position_side=position_side,
                            client_order_id=h_sl_coid,
                        )
                        sl_order = await self._reconcile_stop_result(
                            sl_order,
                            sl_side=sl_side,
                            position_side=position_side,
                            stop_price=float(stop_price),
                            client_order_id=h_sl_coid,
                            context="HARVEST_SL",
                        )
                        if sl_order.error:
                            self._logger.warning(
                                "[%s] Harvest SL placement failed, previous stops kept: %s", self.symbol, sl_order.error
                            )
                        else:
                            self._logger.info("[%s] Harvest: remaining position SL set at %.4f", self.symbol, stop_price)
                            await self._retire_after_ack(kept_stops, sl_order, h_sl_coid, context="HARVEST_MAX_RR")
                        if self.leverage > 0 and self.state.entry_price > 0:
                            pos_side = "LONG" if amt > 0 else "SHORT"
                            zl_sl, _, margin_loss_cap = self._calc_dynamic_zero_liq_stop(self.state.entry_price, pos_side, self.leverage)
                            self._logger.info(
                                "[%s] Harvest: ZERO_LIQUIDATION local-only stop=%.4f (lev=%dx cap=%.2f%%)",
                                self.symbol,
                                zl_sl,
                                self.leverage,
                                margin_loss_cap * 100.0,
                            )
                    except Exception as e:
                        self._logger.warning("[%s] Harvest SL placement failed: %s", self.symbol, e)
                self.state.position_open = True
            else:
                self.state.position_open = False

            await self._cleanup_residual_protective_orders(context="HARVEST_MAX_RR", expect_position_open=abs(amt) > 1e-12)

            self._logger.info("[%s] Harvest complete: reduced %.0f%%, remaining qty=%.6f", self.symbol, HARVEST_RATIO * 100.0, abs(amt))
        except Exception as e:
            self._logger.error("[%s] Failed to handle harvest reduce: %s", self.symbol, e)

    async def _handle_reduce(self, evt: TradeEvent) -> None:
        ratio = float(getattr(evt, "close_ratio", 0.0) or 0.0)
        ratio = max(0.0, min(1.0, ratio))
        if ratio <= 0:
            return
        if self.dry_run:
            self._logger.info(
                "[%s] DRY RUN: Would reduce %.0f%% (reason=%s)",
                self.symbol,
                ratio * 100.0,
                evt.event.value,
            )
            return

        try:
            self._logger.info(
                "[%s] LIVE: Reducing %.0f%% (reason=%s close=%.8f stop=%.8f)",
                self.symbol,
                ratio * 100.0,
                evt.event.value,
                float(getattr(evt, "close_price", 0.0) or 0.0),
                float(getattr(evt, "stop_loss", 0.0) or 0.0),
            )
            # The resting stops stay until the remainder's stop is acknowledged.
            kept_stops = await self._protective_snapshot_or_none("REDUCE")
            pre_pos = await self.client.get_position(self.symbol)
            pre_amt = float(pre_pos.get("positionAmt", 0) or 0.0) if pre_pos else 0.0
            pre_qty = abs(pre_amt)
            rid = self._make_client_order_id("R")
            sent = await self._guarded_close(
                side=("LONG" if pre_amt > 0 else "SHORT") if pre_amt else _evt_side_value(evt),
                reason=str(getattr(evt.event, "value", evt.event) or "REDUCE"),
                coid=rid,
                ratio=ratio,
            )
            if sent.status in {"DEDUPED", "REFUSED"}:
                self._logger.warning("[%s] Reduce not sent: %s", self.symbol, sent.why)
                return
            rid = sent.coid
            order = await self._reconcile_reduce_order_result(
                sent.result,
                reduce_coid=rid,
                pre_qty_abs=pre_qty,
                reduce_ratio=ratio,
                context_tag=str(getattr(evt.event, "value", evt.event) or "REDUCE"),
            )
            if order and order.error:
                self._logger.error("[%s] Reduce failed: %s", self.symbol, order.error)
                return

            if self.state_writer:
                try:
                    await asyncio.sleep(1.0)
                    now_ts = time.time()
                    start_ts = max(float(self.state_writer._state.system_start_time or 0.0), now_ts - 600.0)
                    added = await _backfill_trade_history_from_exchange(
                        self.state_writer,
                        self.client,
                        [self.symbol],
                        start_ts,
                    )
                    if added > 0:
                        for t in reversed(self.state_writer._state.trades):
                            if t.symbol != self.symbol:
                                continue
                            if float(t.closed_at or 0.0) < now_ts - 120:
                                break
                            if not str(getattr(t, "exit_reason_cn", "") or "").strip() or str(getattr(t, "exit_reason_cn", "") or "") == "历史补账":
                                if evt.event == EventType.REDUCE_PRINCIPAL_OUT:
                                    t.exit_reason_cn = "出本金减仓"
                                elif evt.event == EventType.REDUCE_BTC_DIR_REVERSAL:
                                    t.exit_reason_cn = "BTC中短反转减仓"
                                else:
                                    t.exit_reason_cn = "BTC市场急反减仓"
                            if getattr(t, "open_client_order_id", "") in (None, ""):
                                if str(getattr(self, "_last_open_client_order_id", "") or "").strip():
                                    t.open_client_order_id = str(getattr(self, "_last_open_client_order_id", "") or "")
                        self.state_writer.flush()
                except Exception as e:
                    self._logger.warning("[%s] Reduce trade sync failed: %s", self.symbol, e)

            pos = await self.client.get_position(self.symbol)
            amt = float(pos.get("positionAmt", 0.0) or 0.0) if pos else 0.0
            self.state.position_open = abs(amt) > 1e-12
            if pos and self.state.position_open:
                self.state.entry_price = float(pos.get("entryPrice", self.state.entry_price) or self.state.entry_price)
                self.state.unrealized_pnl = float(pos.get("unRealizedProfit", 0) or 0.0)
                try:
                    evt_side = _evt_side_value(evt)
                    sl_side = "SELL" if evt_side == "LONG" else "BUY"
                    position_side = self._exchange_position_side(evt_side or "LONG")
                    if not position_side:
                        self._logger.warning("[%s] POSITION_MODE_UNKNOWN: skip reduce SL", self.symbol)
                    else:
                        sl_qty = abs(amt)
                        if sl_qty > 0 and float(getattr(evt, "stop_loss", 0.0) or 0.0) > 0:
                            sl_coid = ""
                            try:
                                sl_coid = self._make_client_order_id("S")
                            except Exception:
                                sl_coid = ""
                            sl_order = await self.client.place_stop_market_order(
                                symbol=self.symbol,
                                side=sl_side,
                                quantity=sl_qty,
                                stop_price=float(getattr(evt, "stop_loss", 0.0) or 0.0),
                                position_side=position_side,
                                client_order_id=sl_coid,
                            )
                            sl_order = await self._reconcile_stop_result(
                                sl_order,
                                sl_side=sl_side,
                                position_side=position_side,
                                stop_price=float(getattr(evt, "stop_loss", 0.0) or 0.0),
                                client_order_id=sl_coid,
                                context="REDUCE_SL",
                            )
                            if sl_order.error:
                                self._logger.warning("[%s] Reduce SL placement failed: %s", self.symbol, sl_order.error)
                                await self._reduce_sl_failed(kept_stops, side=evt_side, why="REDUCE_SL_REJECTED")
                            else:
                                await self._retire_after_ack(kept_stops, sl_order, sl_coid, context="REDUCE")
                except Exception as e:
                    self._logger.warning("[%s] Reduce SL placement failed: %s", self.symbol, e)
                    await self._reduce_sl_failed(kept_stops, side=_evt_side_value(evt), why="REDUCE_SL_EXCEPTION")

            await self._cleanup_residual_protective_orders(context=evt.event.value, expect_position_open=self.state.position_open)
        except Exception as e:
            self._logger.error("[%s] Failed to reduce position: %s", self.symbol, e)

    def get_status(self) -> dict[str, Any]:
        """Get agent status for monitoring."""
        trader_state = dict(self.trader.get_state() or {})
        try:
            trader_state["ws_diag"] = {
                "interval_ms": int(self._kline_interval_ms),
                "last_msg_ts": float(self._ws_last_msg_ts or 0.0),
                "last_msg_age_sec": float(time.time() - float(self._ws_last_msg_ts or 0.0)) if (self._ws_last_msg_ts or 0.0) else 1e9,
                "last_closed_ms": int(self._last_closed_kline_start_ms or 0),
                "last_close_time_ms": int(self._ws_last_closed_close_time_ms or 0),
                "dup": int(self._ws_dup_count),
                "late": int(self._ws_late_count),
                "gap": int(self._ws_gap_count),
                "gap_bars_total": int(self._ws_gap_bars_total),
                "last_gap_bars": int(self._ws_last_gap_bars),
                "last_gap_from_ms": int(self._ws_last_gap_from_ms),
                "last_gap_to_ms": int(self._ws_last_gap_to_ms),
                "last_anomaly_ts": float(self._ws_last_anomaly_ts or 0.0),
                "recent_closed": list(self._ws_recent_closed)[-5:],
                "cfg_path": str(self._cfg_path or ""),
                "cfg_sha1": str(self._cfg_sha1 or ""),
            }
        except Exception as _e:
            EXCEPTION_LOG.record("main.get_status", _e)
        pos = trader_state.get("position", {})
        if pos:
            try:
                pos = dict(pos)
                if not str(pos.get("open_client_order_id", "") or "").strip():
                    pos["open_client_order_id"] = str(getattr(self, "_last_open_client_order_id", "") or "").strip()
                pos["entry_qty"] = first_positive_qty(
                    pos.get("entry_qty"),
                    pos.get("position_qty"),
                    getattr(self, "_last_open_fill_qty", 0.0),
                    getattr(self, "_last_order_qty", 0.0),
                )
                pos["confirmed"] = bool(pos.get("confirmed", True))
                trader_state["position"] = pos
            except Exception as _e:
                EXCEPTION_LOG.record("main.get_status_position_enrich", _e)

        return {
            "symbol": self.symbol,
            "ready": self._historical_loaded,
            "bar_count": self.trader.bar_count,
            "position_open": self.state.position_open,
            "position_side": pos.get("side", "NONE") if pos else "NONE",
            "position_pnl": self.state.unrealized_pnl,
            "last_price": self.state.last_price,
            "price_change_percent": self.state.price_change_percent,
            "v5_state": trader_state,
            # Zero-Liquidation 状态
            "max_margin_loss_ratio": trader_state.get("max_margin_loss_ratio", 0.8),
            "position_margin_loss_pct": pos.get("margin_loss_pct", 0) if pos else 0,
            # 回撤熔断状态
            "position_drawdown_distance_r": pos.get("drawdown_distance_r", 0) if pos else 0,
            # Dynamic-Gearbox
            "signal_tier": self.trader.signal_tier,
            "leverage": self.leverage,
        }

