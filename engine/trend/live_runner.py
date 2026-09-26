"""Trend Engine live driver: plan + persist Intent only.

Must not perform exchange REST (balance, leverage, place, protect, query).
Execution Worker owns those. Decision-loop timeout must not cancel an in-flight
REST open.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from engine.orthogonal.constants import btc_new_opens_allowed
from engine.orthogonal.decision_engine import DE_CLOSING, DE_TRANSITION, TREND_LIVE
from engine.orthogonal.rolling_book import SymbolWindow
from engine.trend.capital import STAGE_FAST, TrendLeg
from engine.trend.engine import TradePlan, get_trend_engine
from engine.trend.intent_keys import (
    action_event_key,
    claim_action,
    claim_key,
    has_action,
    has_key,
    release_key,
    trend_client_order_id,
    trend_intent_key,
)
from engine.trend.mandate import TrendMandate, mandate_from_decision, mandate_ready
from engine.trend.whitelist import btc_is_executable, trend_trade_symbols

logger = logging.getLogger("engine.trend.live")

def trend_shadow_enabled() -> bool:
    raw = str(os.environ.get("V5_TREND_SHADOW", "1") or "1").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _windows_from_runtime(as_of_ms: int) -> dict[str, SymbolWindow]:
    try:
        from engine.orthogonal.runtime import get_runtime

        return get_runtime().book_ticks.snapshot(as_of_ms=int(as_of_ms or 0), window_s=180.0)
    except Exception:
        return {}


def _account_snapshot(agents: dict[str, Any]) -> tuple[float | None, float | None, float]:
    """Live wallet equity / available. Missing is None, not a default 10000."""
    for ag in (agents or {}).values():
        sw = getattr(ag, "state_writer", None)
        if sw is None:
            continue
        bal = getattr(getattr(sw, "_state", None), "balance", None)
        if bal is None:
            continue
        try:
            total = float(getattr(bal, "total_balance", 0.0) or 0.0)
            upnl = float(getattr(bal, "unrealized_pnl", 0.0) or 0.0)
            avail = float(getattr(bal, "available_balance", 0.0) or 0.0)
            ts = float(getattr(bal, "timestamp", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        equity = total + upnl
        if equity > 0 or total > 0:
            return float(equity), float(avail if avail > 0 else equity), ts
    return None, None, 0.0


def _kill_switch(state_dir: Path | None, agents: dict[str, Any]) -> bool:
    try:
        from engine.live.risk_guards import kill_switch_blocks_opens

        sw = None
        for ag in (agents or {}).values():
            sw = getattr(ag, "state_writer", None)
            if sw is not None:
                break
        if sw is None:
            return True
        blocked, _ = kill_switch_blocks_opens(state_writer=sw, state_dir=state_dir or "")
        return bool(blocked)
    except Exception:
        return True


def _account_ready(agents: dict[str, Any]) -> bool:
    try:
        from engine.live.position_caps import positions_book_unknown

        found = False
        for ag in (agents or {}).values():
            sw = getattr(ag, "state_writer", None)
            if sw is None:
                continue
            found = True
            if positions_book_unknown(sw):
                return False
        return bool(found)
    except Exception:
        return False


def _protection_ready(n_needed: int) -> bool:
    try:
        from engine.live.protection_slots import algo_book_unknown, slots_free

        if algo_book_unknown():
            return False
        return slots_free() >= max(1, int(n_needed))
    except Exception:
        return False


def _cluster_upnl(agents: dict[str, Any], symbols: list[str]) -> float:
    total = 0.0
    want = {str(s).upper() for s in symbols}
    for sym, ag in (agents or {}).items():
        if want and str(sym).upper() not in want:
            continue
        trader = getattr(ag, "trader", None)
        pos = getattr(trader, "_position", None) if trader is not None else None
        if pos is None:
            continue
        try:
            total += float(getattr(pos, "unrealized_pnl", 0.0) or getattr(pos, "upnl", 0.0) or 0.0)
        except Exception:
            continue
    return total


def _open_trend_symbols(agents: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for sym, ag in (agents or {}).items():
        trader = getattr(ag, "trader", None)
        pos = getattr(trader, "_position", None) if trader is not None else None
        if pos is None:
            continue
        try:
            qty = abs(float(getattr(pos, "position_qty", 0.0) or 0.0))
        except Exception:
            qty = 0.0
        if qty <= 1e-12:
            continue
        src = str(getattr(pos, "engine_source", "") or getattr(pos, "owner_engine", "") or "").upper()
        if src == "TREND":
            out.append(str(sym).upper())
    return out


def _protections_ok(agents: dict[str, Any], symbols: list[str]) -> bool:
    try:
        from engine.live.protection_slots import is_unprotected

        for s in symbols:
            if is_unprotected(s):
                return False
        return True
    except Exception:
        return True


def _persist_book(state_dir: Path | None, engine) -> None:
    if state_dir is None:
        return
    try:
        import json

        path = Path(state_dir) / "trend_engine.json"
        path.write_text(json.dumps(engine.to_persist(), ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        logger.exception("[TrendEngine] persist projection failed")


def persist_trend_open_intent(
    *,
    mandate: TrendMandate,
    leg: TrendLeg,
    state_dir: Path | None,
    price: float,
    enqueue: bool = True,
) -> str:
    """Create a durable open Intent. No REST."""
    from engine.live.order_intent import get_store
    from engine.live.order_worker import enqueue_open_intent
    from engine.orthogonal.constants import btc_open_block_reason
    from engine.trader import EventType, Side, TradeEvent
    from engine.live.order_intent import snapshot_trade_event

    if btc_open_block_reason(getattr(leg, "symbol", "") or ""):
        logger.info("[TrendEngine] skip BTC open (observer only) symbol=%s", getattr(leg, "symbol", ""))
        return ""

    rev = str(mandate.decision_id or "")
    key = trend_intent_key(
        trend_event_id=mandate.trend_event_id,
        symbol=leg.symbol,
        direction=mandate.direction,
        capital_stage=leg.stage,
        decision_revision=rev,
    )
    if state_dir and has_key(state_dir, key):
        return key
    if state_dir and not claim_key(state_dir, key):
        return key
    px = float(price or 0.0)
    inv = max(0.004, float(leg.invalidation_pct or 0.012))
    sl = px * (1.0 - inv) if mandate.direction == "LONG" else px * (1.0 + inv)
    evt = TradeEvent(
        event=EventType.OPEN_LONG if mandate.direction == "LONG" else EventType.OPEN_SHORT,
        coin=leg.symbol.replace("USDT", ""),
        timestamp="",
        bar_index=0,
        side=Side.LONG if mandate.direction == "LONG" else Side.SHORT,
        entry_price=px,
        entry_price_raw=px,
        stop_loss=sl,
        risk_distance=abs(px - sl) if px else inv,
        atr_value=abs(px - sl) if px else 0.0,
        position_risk_pct=0.0,
        omega=2.0,
        signal_tier="A",
        engine_source="TREND",
        regime="MARKET_TREND_CLUSTER",
        breakout_price=px,
        entry_mode=leg.stage,
        target_notional_usd=float(getattr(leg, "position_notional", 0.0) or 0.0),
        target_leverage=int(
            getattr(leg, "actual_exchange_leverage", 0)
            or getattr(leg, "requested_exchange_leverage", 0)
            or 0
        ),
        sizing_source="TREND_CAPITAL_ALLOCATOR",
        trend_event_id=str(mandate.trend_event_id or ""),
        decision_revision=rev,
    )
    snap = snapshot_trade_event(evt, evt_side=mandate.direction)
    snap["intent_kind"] = "TREND_OPEN"
    snap["trend_event_id"] = mandate.trend_event_id
    snap["decision_revision"] = rev
    snap["requested_exchange_leverage"] = int(getattr(leg, "requested_exchange_leverage", 0) or 0)
    snap["actual_exchange_leverage"] = int(getattr(leg, "actual_exchange_leverage", 0) or 0)
    snap["position_notional"] = float(getattr(leg, "position_notional", 0.0) or 0.0)
    snap["required_margin"] = float(getattr(leg, "required_margin", 0.0) or 0.0)
    snap["position_leverage"] = float(getattr(leg, "position_leverage", 0.0) or 0.0)
    snap["account_effective_leverage_after"] = float(getattr(leg, "account_effective_leverage_after", 0.0) or 0.0)
    snap["hard_stop_distance"] = float(getattr(leg, "hard_stop_distance", 0.0) or 0.0)
    snap["liquidation_distance"] = float(getattr(leg, "liquidation_distance", 0.0) or 0.0)
    snap["worst_case_loss"] = float(getattr(leg, "worst_case_loss", 0.0) or 0.0)
    snap["liquidation_buffer_passed"] = bool(getattr(leg, "liquidation_buffer_passed", True))
    snap["minimum_exchange_leverage"] = int(getattr(mandate, "minimum_exchange_leverage", 20) or 20)
    shadow = trend_shadow_enabled()
    snap["shadow"] = bool(shadow)
    snap["live_executable"] = not bool(shadow)
    if shadow:
        snap["shadow_mode"] = "TREND"
    qty = 0.0
    try:
        from engine.trend.capital import position_qty

        qty = position_qty(
            allocated_risk_usd=float(getattr(leg, "worst_case_loss", 0.0) or 0.0),
            price=px,
            invalidation_pct=inv,
        )
        if qty <= 0 and px > 0:
            n = float(getattr(leg, "position_notional", 0.0) or 0.0)
            qty = n / px if n > 0 else 0.0
    except Exception:
        qty = 0.0
    store = get_store(state_dir)
    existing = store.get_by_signal(key)
    if existing is not None:
        return key
    coid = trend_client_order_id(
        key, symbol=str(leg.symbol or ""), direction=str(mandate.direction or ""), stage=str(leg.stage or ""),
    )
    from engine.live.order_intent import CoidCollisionError

    try:
        it = store.create(
            signal_id=key,
            client_order_id=coid,
            symbol=leg.symbol,
            side=mandate.direction,
            quantity=float(qty or 0.0),
            origin_engine="TREND",
            entry_mode=leg.stage,
            permission_snapshot_version=rev,
            evt_snapshot=snap,
            emit_event=True,
        )
    except CoidCollisionError as e:
        logger.error(
            "[TrendEngine] COID_COLLISION symbol=%s coid=%s existing=%s/%s",
            getattr(leg, "symbol", ""), coid, e.existing_symbol, e.existing_signal,
        )
        if state_dir:
            release_key(state_dir, key)
        return ""
    if str(getattr(it, "signal_id", "") or "") != key or str(getattr(it, "symbol", "") or "").upper() != str(leg.symbol or "").upper():
        logger.error(
            "[TrendEngine] COID_COLLISION identity mismatch requested=%s/%s returned=%s/%s coid=%s",
            leg.symbol, key, getattr(it, "symbol", ""), getattr(it, "signal_id", ""), coid,
        )
        if state_dir:
            release_key(state_dir, key)
        return ""
    if shadow:
        store.mark_status(
            it.intent_id, "SHADOW", order_state="SHADOW",
            emit_event="SHADOW_VOID", reason="trend_shadow",
        )
        return key
    if enqueue:
        enqueue_open_intent(it)
    return key


def persist_trend_close_intent(
    *,
    event_id: str,
    symbol: str,
    kind: str,
    state_dir: Path | None,
    side: str = "",
    enqueue: bool = True,
) -> str:
    """Durable reduce-only close Intent. No REST."""
    from engine.live.order_intent import get_store
    from engine.live.order_worker import enqueue_open_intent
    from engine.orthogonal.decision_engine import close_client_order_id

    key = action_event_key(kind, trend_event_id=event_id, symbol=symbol)
    if state_dir and has_action(state_dir, key):
        return key
    if state_dir and not claim_action(state_dir, key, payload={"symbol": symbol, "kind": kind}):
        return key
    sid = f"{event_id}|{kind}|{symbol}"
    coid = close_client_order_id(f"{event_id}{kind}", symbol)
    store = get_store(state_dir)
    existing = store.get_by_signal(sid)
    if existing is not None:
        return key
    it = store.create(
        signal_id=sid,
        client_order_id=coid,
        symbol=symbol,
        side=side or "",
        quantity=0.0,
        origin_engine="TREND",
        entry_mode=kind,
        evt_snapshot={"intent_kind": kind, "trend_event_id": event_id, "reduce_only": True},
        emit_event=True,
    )
    if enqueue:
        enqueue_open_intent(it)
    return key


async def run_trend_engine_tick(
    agents: dict[str, Any],
    dec: Any,
    *,
    client: Any = None,
    state_dir: Path | str | None = None,
    as_of_ms: int = 0,
) -> dict[str, Any]:
    """Read local state, persist TradePlan Intents, return. No exchange I/O."""
    _ = client
    sd = Path(state_dir) if state_dir else None
    mandate = mandate_from_decision(dec)
    engine = get_trend_engine()
    out: dict[str, Any] = {"fired": [], "dropped": [], "skipped": "", "stage": "", "shadow": trend_shadow_enabled()}
    st = str(getattr(dec, "state", "") or "")
    if mandate is None and st not in {DE_CLOSING, DE_TRANSITION}:
        out["skipped"] = "no_mandate"
        return out
    windows = _windows_from_runtime(int(as_of_ms or getattr(dec, "as_of_ms", 0) or 0))
    open_syms = _open_trend_symbols(agents)
    whitelist = trend_trade_symbols(list((agents or {}).keys()))

    if st in {DE_CLOSING, DE_TRANSITION}:
        eid = str(getattr(dec, "trend_event_id", "") or getattr(mandate, "trend_event_id", "") or "")
        if eid and open_syms:
            kind = "E4_EXIT" if st == DE_CLOSING else "E4_EXIT"
            akey = action_event_key(kind, trend_event_id=eid)
            if sd is None or not has_action(sd, akey):
                if sd is not None:
                    claim_action(sd, akey, payload={"symbols": open_syms, "state": st})
                for su in open_syms:
                    persist_trend_close_intent(event_id=eid, symbol=su, kind=kind, state_dir=sd)
                    out["dropped"].append(su)
            if not open_syms:
                engine.mark_closed(eid, reason=st)
        _persist_book(sd, engine)
        return out

    if mandate is None or st not in TREND_LIVE:
        out["skipped"] = "not_trend_live"
        return out
    if str(mandate.close_barrier or "").upper() != "PASSED":
        out["skipped"] = f"close_barrier={mandate.close_barrier}"
        return out

    ks = _kill_switch(sd, agents)
    acct = _account_ready(agents)
    live_eq, live_avail, live_eq_ts = _account_snapshot(agents)
    row = engine.book.get(mandate.trend_event_id)
    prev_level = ""
    if row and row.level_history:
        prev_level = str(row.level_history[-1] or "")
    if row and mandate.trend_level and mandate.trend_level != prev_level:
        row.level_history.append(mandate.trend_level)

    ev = mandate.evidence_snapshot or {}
    resonance_ok = bool(ev.get("resonance_ok", True))
    volume_ok = bool(ev.get("volume_ok", False))
    btc_ret = float(ev.get("btc_return_180s") or 0.0)
    sign = 1.0 if mandate.direction == "LONG" else -1.0
    btc_giveback = (btc_ret * sign) < 0.006

    if open_syms and prev_level and prev_level != mandate.trend_level:
        kind = f"DELEVERAGE_{prev_level}_TO_{mandate.trend_level}"
        akey = action_event_key(kind, trend_event_id=mandate.trend_event_id, from_level=prev_level, to_level=mandate.trend_level)
        if sd is None or not has_action(sd, akey):
            manage = engine.plan_manage(
                mandate,
                open_symbols=open_syms,
                scores={s: 0.0 for s in open_syms},
                decision_state=st,
                prev_level=prev_level,
            )
            if sd is not None:
                claim_action(
                    sd,
                    akey,
                    payload={
                        "target_risk": float(mandate.risk_budget_multiplier),
                        "drop": list(manage.drop_symbols),
                    },
                )
            for su in manage.drop_symbols:
                persist_trend_close_intent(event_id=mandate.trend_event_id, symbol=su, kind=kind, state_dir=sd)
                out["dropped"].append(su)

    if not engine.book.stage_done(mandate.trend_event_id, STAGE_FAST):
        n_guess = max(1, int(mandate.max_symbols or 1))
        ok, why = mandate_ready(
            mandate,
            data_ready=bool(windows),
            account_ready=acct,
            kill_switch=ks,
            protection_ready=_protection_ready(n_guess),
            already_executed=engine.event_closed(mandate.trend_event_id),
        )
        if not ok:
            out["skipped"] = why
            _persist_book(sd, engine)
            return out
        if btc_new_opens_allowed() and not btc_is_executable(agents) and "BTCUSDT" not in whitelist:
            out["skipped"] = "btc_not_executable"
            _persist_book(sd, engine)
            return out
        plan = engine.plan_entry(
            mandate,
            windows,
            data_ready=bool(windows),
            account_ready=acct,
            kill_switch=ks,
            protection_ready=_protection_ready(n_guess),
            whitelist=whitelist,
            equity=live_eq,
            available_balance=live_avail,
            equity_ts=live_eq_ts,
        )
        out["stage"] = STAGE_FAST
        out["skipped"] = plan.skip_reason
        if plan.ok:
            if not _protection_ready(len(plan.legs)):
                out["skipped"] = "protection_not_ready"
            else:
                out["fired"] = _persist_plan(
                    engine, mandate, plan, windows, sd,
                    live_equity=live_eq, available_balance=live_avail,
                )
        _persist_book(sd, engine)
        if plan.event_id:
            engine.book.append_jsonl(sd, plan.event_id)
        return out

    nxt = engine.next_add_stage(mandate.trend_event_id, mandate.trend_level)
    if nxt:
        add_plan = engine.plan_add(
            mandate,
            windows,
            stage=nxt,
            cluster_upnl=_cluster_upnl(agents, open_syms),
            protections_ok=_protections_ok(agents, open_syms),
            remaining_budget=engine.remaining_budget(mandate),
            resonance_ok=resonance_ok,
            volume_ok=volume_ok,
            btc_giveback=btc_giveback,
            account_unknown=not acct,
            whitelist=whitelist,
            equity=live_eq,
            available_balance=live_avail,
            equity_ts=live_eq_ts,
        )
        out["stage"] = nxt
        out["skipped"] = add_plan.skip_reason
        if add_plan.ok:
            extra = max(1, len(add_plan.legs))
            if not _protection_ready(extra):
                out["skipped"] = "protection_not_ready_for_add"
            else:
                out["fired"] = _persist_plan(
                    engine, mandate, add_plan, windows, sd,
                    live_equity=live_eq, available_balance=live_avail,
                )
        _persist_book(sd, engine)
        return out

    _persist_book(sd, engine)
    return out


def _persist_plan(
    engine,
    mandate: TrendMandate,
    plan: TradePlan,
    windows: dict[str, SymbolWindow],
    state_dir: Path | None,
    *,
    live_equity: float | None = None,
    available_balance: float | None = None,
) -> list[str]:
    from engine.trend.leverage import revalidate_at_execute

    fired: list[str] = []
    committed: list[TrendLeg] = []
    live_lev_plan = 0
    for leg in plan.legs:
        sid = engine.signal_id(leg, mandate.trend_event_id)
        if engine.book.already_intent(mandate.trend_event_id, sid):
            continue
        ok, why = revalidate_at_execute(
            plan_equity=float(getattr(plan, "equity_used", 0.0) or 0.0),
            live_equity=float(live_equity or 0.0),
            required_margin=float(getattr(leg, "required_margin", 0.0) or 0.0),
            available_balance=float(available_balance or 0.0),
            plan_leverage=int(getattr(leg, "actual_exchange_leverage", 0) or 0),
            live_leverage=int(getattr(leg, "actual_exchange_leverage", 0) or 0),
        )
        if not ok:
            logger.warning(
                "[TrendEngine] revalidate skip symbol=%s event=%s why=%s",
                leg.symbol, mandate.trend_event_id, why,
            )
            continue
        win = windows.get(leg.symbol)
        px = float(getattr(win, "price_now", 0.0) or 0.0)
        key = persist_trend_open_intent(mandate=mandate, leg=leg, state_dir=state_dir, price=px)
        if not key:
            continue
        engine.commit_leg(mandate.trend_event_id, sid)
        committed.append(leg)
        fired.append(leg.symbol)
        live_lev_plan = int(getattr(leg, "actual_exchange_leverage", 0) or 0)
    if committed:
        engine.commit_stage(mandate.trend_event_id, plan.stage, committed)
        logger.info(
            "[TrendEngine] persist %s event=%s level=%s fired=%s lev=%s shadow=%s",
            plan.stage, mandate.trend_event_id, mandate.trend_level, fired,
            live_lev_plan, trend_shadow_enabled(),
        )
    return fired
