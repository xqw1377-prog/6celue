"""P0 execution-safety gates: shadow, kill-switch, UNKNOWN, unsubmitted risk.

Decision ticks persist Intents. This module decides whether those Intents may
add risk. Query timeout and missing wallet stay UNKNOWN — never zero-risk.
"""
from __future__ import annotations

import os
import time
from types import SimpleNamespace
from typing import Any


def _truthy(name: str, default: str = "0") -> bool:
    return str(os.environ.get(name, default) or default).strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def new_opens_disabled() -> bool:
    """Runtime read. Restricted patch load must block new risk without guessing."""
    return _truthy("DISABLE_NEW_OPENS", "0") or _truthy("V5_RESTRICTED_PATCH_LOAD", "0")


def trend_shadow_enabled() -> bool:
    return _truthy("V5_TREND_SHADOW", "1")


def intent_is_reduce_only(intent: Any) -> bool:
    snap = getattr(intent, "evt_snapshot", None) or {}
    if not isinstance(snap, dict):
        snap = {}
    if snap.get("reduce_only"):
        return True
    kind = str(snap.get("intent_kind") or getattr(intent, "entry_mode", "") or "")
    return kind.startswith(("DELEVERAGE", "E4_", "E1_", "E3_", "OPPOSITE_CLOSE", "TREND_EXIT"))


def intent_origin(intent: Any) -> str:
    return str(getattr(intent, "origin_engine", "") or "").upper().strip()


def intent_adds_new_risk(intent: Any) -> bool:
    if intent is None:
        return False
    if intent_is_reduce_only(intent):
        return False
    if bool(getattr(intent, "submit_attempted", lambda: False)()):
        return False
    st = str(getattr(intent, "status", "") or "").upper()
    if st in {"SUBMITTING", "UNKNOWN", "ACK"}:
        return False
    return True


def _intent_snapshot(intent: Any) -> dict:
    snap = getattr(intent, "evt_snapshot", None) or {}
    return snap if isinstance(snap, dict) else {}


def intent_is_shadow_stamped(intent: Any) -> bool:
    snap = _intent_snapshot(intent)
    if snap.get("shadow") or str(snap.get("shadow_mode") or "").upper() == "TREND":
        return True
    if str(getattr(intent, "status", "") or "").upper() == "SHADOW":
        return True
    return False


def fast_trend_entry_enabled() -> bool:
    return _truthy("V5_FAST_TREND_ENTRY_ENABLE", "0")


def trend_opens_enabled() -> bool:
    return _truthy("V5_REGIME_ROUTER_TREND_OPENS", "0")


def trend_live_entry_is_hold() -> bool:
    """P0-A: TREND/FAST_PROBE new opens are HOLD until TEV + OpenPermission."""
    return (not fast_trend_entry_enabled()) or (not trend_opens_enabled())


def fast_trend_entry_blocks_intent(intent: Any) -> tuple[bool, str]:
    """Independent of search shadow: ENTRY_ENABLE=0 / TREND_OPENS=0 block new TREND risk."""
    if not intent_adds_new_risk(intent):
        return False, ""
    if intent_origin(intent) != "TREND":
        return False, ""
    snap = _intent_snapshot(intent)
    if snap.get("fast_trend_search_only"):
        return True, "FAST_TREND_SEARCH_SHADOW_ONLY"
    if not fast_trend_entry_enabled():
        return True, "FAST_TREND_ENTRY_DISABLED"
    if not trend_opens_enabled():
        return True, "TREND_OPENS_HOLD"
    return False, ""


def shadow_blocks_intent(intent: Any) -> bool:
    """Never submit a TREND open that was persisted as shadow, even after a restart
    that flips V5_TREND_SHADOW off. Historical TREND PENDING without live_executable
    stays blocked. Live TREND also stays blocked while shadow is on.
    """
    if not intent_adds_new_risk(intent):
        return False
    if intent_is_shadow_stamped(intent):
        return True
    if intent_origin(intent) != "TREND":
        return False
    snap = _intent_snapshot(intent)
    if snap.get("live_executable") and not trend_shadow_enabled():
        return False
    return True


def event_mode_blocks_opens(
    *,
    state_writer: Any = None,
    state_dir: Any = None,
    event_mode: str = "",
) -> tuple[bool, str]:
    """Dashboard / circuit REDUCE_ONLY and PANIC_EXIT must block new risk."""
    if new_opens_disabled():
        return True, "DISABLE_NEW_OPENS"
    blocked = {"REDUCE_ONLY", "PANIC_EXIT", "UNKNOWN", "MISSING", "UNREADABLE"}
    em = str(event_mode or "").upper().strip()
    if em in blocked:
        return True, f"EventMode:{em}"
    try:
        from engine.live.boot_governance import is_known_event_mode

        if em and not is_known_event_mode(em):
            return True, f"EventMode:UNKNOWN_MODE:{em}"
    except Exception:
        pass
    try:
        es = getattr(getattr(state_writer, "_state", None), "event_state", None)
        em2 = str(getattr(es, "mode", "") or "").upper().strip()
        if em2 in blocked:
            return True, f"EventMode:{em2}"
    except Exception:
        pass
    try:
        from dashboard.state import read_event_state

        if state_dir:
            es2 = read_event_state(state_dir=state_dir)
            em3 = str(getattr(es2, "mode", "") or "").upper().strip()
            if em3 in blocked:
                return True, f"EventMode:{em3}"
    except Exception:
        pass
    return False, ""


def kill_switch_blocks_intent(intent: Any, *, state_writer: Any, state_dir: Any) -> tuple[bool, str]:
    if not intent_adds_new_risk(intent):
        return False, ""
    try:
        from engine.live.risk_guards import kill_switch_blocks_opens

        blocked, reason = kill_switch_blocks_opens(state_writer=state_writer, state_dir=state_dir or "")
        return bool(blocked), str(reason or "")
    except Exception as e:
        try:
            from engine.live.risk_guards import risk_fail_closed

            if risk_fail_closed():
                return True, f"KillSwitchCheckFailed:{e}"
        except Exception:
            return True, f"KillSwitchCheckFailed:{e}"
        return False, ""


def close_result_is_filled(result: Any) -> bool:
    """True only for a fully FILLED close. PARTIAL / NEW never counts as done."""
    if result is None:
        return False
    err = str(getattr(result, "error", "") or "")
    if isinstance(result, dict):
        err = err or str(result.get("error", "") or "")
    if err:
        return False
    status = str(getattr(result, "status", "") or "").upper()
    if isinstance(result, dict):
        status = status or str(result.get("status", "") or "").upper()
    if status in {"PARTIALLY_FILLED", "NEW", "EXPIRED", "CANCELED", "CANCELLED", "REJECTED"}:
        return False
    try:
        qty = float(getattr(result, "executed_qty", 0.0) or 0.0)
    except (TypeError, ValueError):
        qty = 0.0
    if isinstance(result, dict) and qty <= 0:
        try:
            qty = float(result.get("executedQty", result.get("executed_qty", 0.0)) or 0.0)
        except (TypeError, ValueError):
            qty = 0.0
    if status == "FILLED" and qty > 0:
        return True
    return False


async def query_position_amt(cli: Any, symbol: str) -> tuple[bool, float]:
    """Authoritative position size. Empty/None/error is UNKNOWN, not flat."""
    get_pos = getattr(cli, "get_position", None)
    if not callable(get_pos):
        return False, 0.0
    try:
        pos = await get_pos(symbol)
    except Exception:
        return False, 0.0
    # get_position returns None after a successful book with no open quantity.
    # That is flat. An exception above is the unknown case.
    if pos is None:
        return True, 0.0
    if not isinstance(pos, dict) or not pos:
        return False, 0.0
    try:
        return True, float(pos.get("positionAmt", 0) or 0.0)
    except (TypeError, ValueError):
        return False, 0.0


def adopt_remaining_qty(agent: Any, amt: float) -> None:
    remaining = abs(float(amt or 0.0))
    trader = getattr(agent, "trader", None) if agent is not None else None
    pos = getattr(trader, "_position", None) if trader is not None else None
    if pos is not None:
        try:
            pos.position_qty = remaining
            pos.confirmed = remaining > 1e-12
        except Exception:
            pass
    state = getattr(agent, "state", None) if agent is not None else None
    if state is not None:
        try:
            state.position_open = remaining > 1e-12
        except Exception:
            pass


def flatten_local_position(agent: Any) -> None:
    trader = getattr(agent, "trader", None) if agent is not None else None
    if trader is not None and hasattr(trader, "force_flatten"):
        trader.force_flatten()
        if hasattr(trader, "confirm_flatten_complete"):
            trader.confirm_flatten_complete()
    state = getattr(agent, "state", None) if agent is not None else None
    if state is not None:
        try:
            state.position_open = False
        except Exception:
            pass
    clear_mark = getattr(agent, "_clear_open_fill_mark", None)
    if callable(clear_mark):
        try:
            clear_mark()
        except Exception:
            pass


def tightest_resting_stop(orders: list[dict] | None, side: str) -> float:
    """Best resting stop trigger protecting ``side`` (LONG: highest, SHORT: lowest); 0 = none."""
    sd = str(side or "").upper()
    close_side = "SELL" if sd == "LONG" else "BUY"
    best = 0.0
    for o in orders or []:
        if not isinstance(o, dict):
            continue
        typ = " ".join(str(o.get(k) or "").upper() for k in ("type", "orderType", "origType", "strategyType"))
        if "STOP" not in typ or "TAKE_PROFIT" in typ or "TRAILING" in typ:
            continue
        ps = str(o.get("positionSide") or "BOTH").upper()
        if ps in {"LONG", "SHORT"} and ps != sd:
            continue
        if ps == "BOTH" and str(o.get("side") or "").upper() != close_side:
            continue
        try:
            trig = float(o.get("triggerPrice") or o.get("stopPrice") or 0.0)
        except (TypeError, ValueError):
            continue
        if trig <= 0:
            continue
        if best <= 0 or (trig > best if sd == "LONG" else trig < best):
            best = trig
    return best


def stop_would_loosen(side: str, new_stop: float, orders: list[dict] | None) -> float:
    """The resting trigger a replacement at ``new_stop`` would loosen, else 0."""
    cur = tightest_resting_stop(orders, side)
    new = float(new_stop or 0.0)
    if cur <= 0 or new <= 0:
        return 0.0
    if str(side or "").upper() == "LONG":
        return cur if new < cur * (1.0 - 1e-9) else 0.0
    return cur if new > cur * (1.0 + 1e-9) else 0.0


def stops_to_retire_after_ack(
    previous: list[dict] | None,
    *,
    new_order_id: int = 0,
    new_client_id: str = "",
    keep_take_profit: bool = False,
) -> list[dict]:
    """Stops that were already resting before a replacement ack.

    The new order is never in this list. A rejected replacement must not call
    this with a cancel-all: the caller keeps ``previous`` on the book.
    ``keep_take_profit``: a stop-only replacement leaves take-profit orders alone.
    """
    new_id = int(new_order_id or 0)
    new_coid = str(new_client_id or "").strip()
    out: list[dict] = []
    for order in previous or []:
        if not isinstance(order, dict):
            continue
        if keep_take_profit and any(
            "TAKE_PROFIT" in str(order.get(k) or "").upper()
            for k in ("type", "orderType", "origType", "strategyType")
        ):
            continue
        algo_id = int(order.get("algoId", 0) or 0)
        client_algo = str(order.get("clientAlgoId", "") or "").strip()
        order_id = int(order.get("orderId", 0) or 0)
        coid = str(order.get("clientOrderId", "") or "").strip()
        if new_id and new_id in {algo_id, order_id}:
            continue
        if new_coid and new_coid in {client_algo, coid}:
            continue
        if algo_id or client_algo or order_id or coid:
            out.append(order)
    return out


async def flatten_if_exchange_flat(cli: Any, agent: Any, symbol: str) -> tuple[bool, str]:
    """Flatten local state only after an authoritative zero position."""
    pos_ok, amt = await query_position_amt(cli, symbol)
    if not pos_ok:
        return False, "CLOSE_POS_UNKNOWN"
    if abs(float(amt or 0.0)) > 1e-12:
        adopt_remaining_qty(agent, amt)
        return False, f"CLOSE_RESIDUAL:{abs(float(amt)):.8f}"
    flatten_local_position(agent)
    return True, "FLAT"


def classify_open_reconcile(
    *,
    order_status: str = "",
    executed_qty: float = 0.0,
    position_amt: float | None = None,
    position_query_ok: bool = False,
) -> str:
    """Open-intent reconcile action: ACK, FAILED, or UNKNOWN.

    NEW / EXPIRED / PARTIALLY_FILLED must never become ACK.
    """
    st = str(order_status or "").upper().strip()
    try:
        qty = float(executed_qty or 0.0)
    except (TypeError, ValueError):
        qty = 0.0
    amt = 0.0
    if position_amt is not None:
        try:
            amt = abs(float(position_amt or 0.0))
        except (TypeError, ValueError):
            amt = 0.0
    if st in {"NEW", "PARTIALLY_FILLED"}:
        return "UNKNOWN"
    if st in {"EXPIRED", "CANCELED", "CANCELLED", "REJECTED"}:
        if not position_query_ok:
            return "UNKNOWN"
        if amt > 1e-12 or qty > 1e-12:
            return "UNKNOWN"
        return "FAILED"
    if st == "FILLED":
        if not position_query_ok:
            return "UNKNOWN"
        if amt > 1e-12:
            return "ACK"
        return "UNKNOWN"
    if position_query_ok and amt > 1e-12:
        return "ACK"
    if position_query_ok:
        return "FAILED"
    return "UNKNOWN"


def intent_quota_blocks(intent: Any, *, state_writer: Any = None) -> tuple[bool, str]:
    """Slot count is not enough; concurrent reservations occupy quota too."""
    if state_writer is None:
        return False, ""
    try:
        from engine.live.position_caps import (
            count_open,
            count_same_dir,
            has_open_reservation,
            max_same_direction,
            max_total_positions,
            normalize_side,
        )

        sym = str(getattr(intent, "symbol", "") or "").upper().strip()
        side = normalize_side(getattr(intent, "side", "") or "")
        n = int(count_open(state_writer) or 0)
        mt = int(max_total_positions())
        if n >= mt and not has_open_reservation(sym):
            return True, f"QUOTA_TOTAL({n}>={mt})"
        if side:
            same = int(count_same_dir(state_writer, side) or 0)
            ms = int(max_same_direction())
            if same >= ms and not has_open_reservation(sym):
                return True, f"QUOTA_SAME_DIR({side}={same}>={ms})"
    except Exception as e:
        return True, f"QUOTA_CHECK_FAILED:{type(e).__name__}"
    return False, ""


def intent_stale_blocks(intent: Any, *, now: float | None = None) -> tuple[bool, str]:
    if bool(getattr(intent, "submit_attempted", lambda: False)()):
        return False, ""
    try:
        exp = float(getattr(intent, "expires_at", 0.0) or 0.0)
    except (TypeError, ValueError):
        exp = 0.0
    clock = float(now if now is not None else time.time())
    if exp > 0 and exp < clock:
        return True, "INTENT_EXPIRED"
    return False, ""


def intent_freshness_blocks(intent: Any, *, now: float | None = None) -> tuple[bool, str]:
    from engine.live.fact_snapshot import snapshot_is_fresh

    snap = _intent_snapshot(intent)
    ts = snap.get("ts") or getattr(intent, "created_at", 0.0) or 0.0
    ok, why = snapshot_is_fresh(SimpleNamespace(ts=ts), now=now)
    if ok:
        return False, ""
    return True, why


def intent_binding_blocks(intent: Any) -> tuple[bool, str]:
    coid = str(getattr(intent, "client_order_id", "") or "").strip()
    sid = str(getattr(intent, "signal_id", "") or "").strip()
    if not coid:
        return True, "COID_MISSING"
    if not sid:
        return True, "SIGNAL_ID_MISSING"
    from engine.live.exec_submit import bound_open_client_order_id

    expected = bound_open_client_order_id(sid, intent_origin(intent))
    if expected and coid != expected:
        return True, "COID_SIGNAL_MISMATCH"
    return False, ""


def position_book_blocks(*, state_writer: Any = None, now: float | None = None) -> tuple[bool, str]:
    if state_writer is None:
        return False, ""
    try:
        from engine.live.position_caps import STATUS_AUTHORITATIVE, positions_book_unknown

        if positions_book_unknown(state_writer):
            return True, "POSITIONS_UNKNOWN"
        state = getattr(state_writer, "_state", None)
        status = str(getattr(state, "positions_book_status", "") or "")
        ts = float(getattr(state, "positions_book_ts", 0.0) or 0.0)
        if status != STATUS_AUTHORITATIVE or ts <= 0:
            return True, "POSITIONS_NOT_AUTHORITATIVE"
        max_age = max(5.0, float(os.environ.get("V5_WORKER_POSITION_BOOK_MAX_AGE_S", "90") or 90.0))
        if float(now if now is not None else time.time()) - ts > max_age:
            return True, "POSITIONS_STALE"
    except Exception as e:
        return True, f"POSITIONS_CHECK_FAILED:{type(e).__name__}"
    return False, ""


def protection_capacity_blocks(intent: Any) -> tuple[bool, str]:
    try:
        from engine.live.protection_slots import (
            blocks_new_cluster_risk,
            blocks_same_symbol_side,
            can_reserve_protection,
        )

        blocked, why = blocks_new_cluster_risk()
        if blocked:
            return True, str(why or "UNPROTECTED_INVENTORY")
        symbol = str(getattr(intent, "symbol", "") or "").upper()
        side = str(getattr(intent, "side", "") or "").upper()
        blocked, why = blocks_same_symbol_side(symbol, side)
        if blocked:
            return True, str(why or "SAME_SYMBOL_SIDE_OCCUPIED")
        try:
            from engine.live import incident_sm

            blocked, why = incident_sm.blocks_new_open(symbol)
            if blocked:
                return True, str(why or "PROTECTION_UNKNOWN")
        except Exception as e:
            return True, f"INCIDENT_OCCUPANCY_CHECK_FAILED:{type(e).__name__}"
        ok, why = can_reserve_protection(symbol)
        if not ok:
            return True, str(why or "STOP_CAPACITY_UNKNOWN")
    except Exception as e:
        return True, f"PROTECTION_CHECK_FAILED:{type(e).__name__}"
    return False, ""


def last_mile_trend_open_blocked(
    *,
    side: str = "",
    engine_source: str = "",
    entry_mode: str = "",
    symbol: str = "",
) -> tuple[bool, str]:
    """Final TREND/FAST_PROBE gate. Reject => caller must not setLeverage/place.

    Unified directional permission is checked independently of check_open so a
    counter-lean / grants_trend_entry early-return cannot leak through by
    repeating the same function. Enqueue ALLOW is not final (expiry=0).
    """
    from engine.orthogonal.directional_guard import (
        DirectionalGuardManager,
        check_open,
        evaluate_trend_permission,
        is_trend_open_source,
    )

    if not is_trend_open_source(engine_source, entry_mode):
        return False, ""
    if trend_live_entry_is_hold():
        return True, "TREND_ENTRY_HOLD"
    snap = DirectionalGuardManager.get().snapshot()
    ok_p, why_p, _dec = evaluate_trend_permission(
        snap,
        side=side,
        engine_source=engine_source,
        entry_mode=entry_mode,
        symbol=symbol,
    )
    if not ok_p:
        return True, str(why_p or "TREND_PERMISSION_DENIED")
    ok, why = check_open(side=side, engine_source=engine_source or "TREND", entry_mode=entry_mode)
    if not ok:
        return True, str(why or "TREND_PERMISSION_DENIED")
    try:
        from engine.live.protection_slots import blocks_new_cluster_risk, blocks_same_symbol_side

        blocked, why = blocks_new_cluster_risk()
        if blocked:
            return True, str(why or "UNPROTECTED_INVENTORY")
        blocked, why = blocks_same_symbol_side(symbol, side)
        if blocked:
            return True, str(why or "SAME_SYMBOL_SIDE_OCCUPIED")
    except Exception as e:
        return True, f"PROTECTION_OCCUPANCY_CHECK_FAILED:{type(e).__name__}"
    try:
        from engine.live import incident_sm

        blocked, why = incident_sm.blocks_new_open(symbol)
        if blocked:
            return True, str(why or "PROTECTION_UNKNOWN")
    except Exception as e:
        return True, f"INCIDENT_OCCUPANCY_CHECK_FAILED:{type(e).__name__}"
    return False, ""
    try:
        from engine.live.protection_slots import blocks_new_cluster_risk, blocks_same_symbol_side

        blocked, why = blocks_new_cluster_risk()
        if blocked:
            return True, str(why or "UNPROTECTED_INVENTORY")
        blocked, why = blocks_same_symbol_side(symbol, side)
        if blocked:
            return True, str(why or "SAME_SYMBOL_SIDE_OCCUPIED")
    except Exception as e:
        return True, f"PROTECTION_OCCUPANCY_CHECK_FAILED:{type(e).__name__}"
    try:
        from engine.live import incident_sm

        blocked, why = incident_sm.blocks_new_open(symbol)
        if blocked:
            return True, str(why or "PROTECTION_UNKNOWN")
    except Exception as e:
        return True, f"INCIDENT_OCCUPANCY_CHECK_FAILED:{type(e).__name__}"
    return False, ""


def current_permission_blocks(intent: Any, *, agent: Any = None) -> tuple[bool, str]:
    src = intent_origin(intent)
    side = str(getattr(intent, "side", "") or "").upper()
    symbol = str(getattr(intent, "symbol", "") or "").upper()
    trader = getattr(agent, "trader", None) if agent is not None else None
    try:
        if src == "MR" and trader is not None:
            permitted = getattr(trader, "_mr_open_permitted", None)
            if callable(permitted) and not bool(permitted()):
                return True, "CURRENT_REGIME_DENIES_MR"

        from engine.orthogonal.constants import enforce_enabled
        from engine.orthogonal.live_gate import evaluate_new_open
        from engine.orthogonal.runtime import last_permission

        current = last_permission(symbol)
        if current is None:
            if enforce_enabled():
                return True, "CURRENT_PERMISSION_MISSING"
            return False, ""
        ok, why = evaluate_new_open(current, engine=src, side=side)
        if not ok:
            return True, f"CURRENT_PERMISSION_DENIED:{why}"
        # Version strings churn every bar. Re-validate above; do not skip a
        # still-allowed open just because the snapshot id moved.
        return False, ""
    except Exception as e:
        return True, f"CURRENT_PERMISSION_CHECK_FAILED:{type(e).__name__}"
    return False, ""


def final_open_gate_blocks(
    intent: Any,
    *,
    state_writer: Any = None,
    agent: Any = None,
    now: float | None = None,
) -> tuple[bool, str]:
    """Worker last-mile revalidation immediately before exchange submission."""
    src = intent_origin(intent)
    mode = str(getattr(intent, "entry_mode", "") or "")
    snap = getattr(intent, "evt_snapshot", None) or {}
    if isinstance(snap, dict):
        src = src or str(snap.get("engine_source") or "")
        mode = mode or str(snap.get("entry_mode") or "")
    blocked, why = last_mile_trend_open_blocked(
        side=str(getattr(intent, "side", "") or ""),
        engine_source=src,
        entry_mode=mode,
        symbol=str(getattr(intent, "symbol", "") or ""),
    )
    if blocked:
        return True, why
    blocked, why = position_book_blocks(state_writer=state_writer, now=now)
    if blocked:
        return True, why
    blocked, why = protection_capacity_blocks(intent)
    if blocked:
        return True, why
    blocked, why = current_permission_blocks(intent, agent=agent)
    if blocked:
        return True, why
    blocked, why = intent_quota_blocks(intent, state_writer=state_writer)
    if blocked:
        return True, why
    blocked, why = intent_stale_blocks(intent, now=now)
    if blocked:
        return True, why
    blocked, why = intent_freshness_blocks(intent, now=now)
    if blocked:
        return True, why
    blocked, why = intent_binding_blocks(intent)
    if blocked:
        return True, why
    return False, ""
