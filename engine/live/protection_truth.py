"""Four-state protection-book truth.

KNOWN_PROTECTED / KNOWN_UNPROTECTED / UNKNOWN / INVALID must not be
collapsed into [] or None. Empty list is UNPROTECTED only when both
regular and algo books were successfully returned as lists.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable

logger = logging.getLogger(__name__)

KNOWN_PROTECTED = "KNOWN_PROTECTED"
KNOWN_UNPROTECTED = "KNOWN_UNPROTECTED"
UNKNOWN = "UNKNOWN"
INVALID = "INVALID"

SL_PRESENT = "SL_PRESENT"
SL_MISSING = "SL_MISSING"
SL_UNKNOWN = "SL_UNKNOWN"
TP_PRESENT = "TP_PRESENT"
TP_MISSING = "TP_MISSING"
TP_UNKNOWN = "TP_UNKNOWN"
TP_REJECTED = "TP_REJECTED"

_SL_TYPES = frozenset({
    "STOP_MARKET", "STOP", "STOP_LOSS", "STOP_LOSS_MARKET", "TRAILING_STOP_MARKET",
})
_TP_TYPES = frozenset({"TAKE_PROFIT", "TAKE_PROFIT_MARKET"})

_LAST_KNOWN: dict[str, dict[str, Any]] = {}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError):
        return float(default)


def unknown_deadline_s() -> float:
    v = _env_float("V5_PROTECTION_UNKNOWN_DEADLINE_S", 90.0)
    return v if v > 0 else 90.0


@dataclass
class ProtectionSnapshot:
    state: str
    orders: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    book_known: bool = False
    symbol: str = ""
    checked_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "book_known": bool(self.book_known),
            "orders": list(self.orders),
            "error": str(self.error or ""),
            "state": str(self.state),
            "symbol": str(self.symbol or ""),
        }


class ProtectionBookUnknown(Exception):
    def __init__(self, error: str = "UNKNOWN", raw: Any = None):
        self.error = str(error or "UNKNOWN")
        self.raw = raw
        super().__init__(self.error)


def reset_for_tests() -> None:
    _LAST_KNOWN.clear()


def remember_known(symbol: str, snap: ProtectionSnapshot) -> None:
    sym = str(symbol or "").upper().strip()
    if not sym:
        return
    if snap.state not in {KNOWN_PROTECTED, KNOWN_UNPROTECTED, INVALID}:
        return
    _LAST_KNOWN[sym] = {
        "state": snap.state,
        "ts": float(snap.checked_at or time.time()),
        "orders": list(snap.orders),
    }


def last_known(symbol: str) -> dict[str, Any] | None:
    return _LAST_KNOWN.get(str(symbol or "").upper().strip())


def book_payload_known(open_orders: Any, open_algo_orders: Any) -> bool:
    return isinstance(open_orders, list) and isinstance(open_algo_orders, list)


def malformed_reason(open_orders: Any, open_algo_orders: Any) -> str:
    if open_orders is None or open_algo_orders is None:
        return "NULL_RESPONSE"
    if not isinstance(open_orders, list):
        return f"MALFORMED_RESPONSE:openOrders:{type(open_orders).__name__}"
    if not isinstance(open_algo_orders, list):
        return f"MALFORMED_RESPONSE:openAlgoOrders:{type(open_algo_orders).__name__}"
    return ""


def classify_orders(
    orders: list[dict[str, Any]],
    *,
    symbol: str = "",
    side: str = "",
    position_side: str = "",
    quantity: float = 0.0,
    stop_price: float = 0.0,
    has_matching: Callable[..., bool] | None = None,
) -> str:
    """Classify a *known* book. Caller must already know both fetches were lists."""
    if not orders:
        return KNOWN_UNPROTECTED
    if has_matching is None:
        return KNOWN_PROTECTED
    try:
        ok = bool(
            has_matching(
                orders,
                side=str(side or ""),
                position_side=str(position_side or ""),
                stop_price=float(stop_price or 0.0),
                quantity=float(quantity or 0.0),
            )
        )
    except Exception:
        return INVALID
    if ok:
        return KNOWN_PROTECTED
    return INVALID


def snapshot_from_payloads(
    open_orders: Any,
    open_algo_orders: Any,
    *,
    symbol: str = "",
    protective_filter: Callable[[dict[str, Any]], bool] | None = None,
    side: str = "",
    position_side: str = "",
    quantity: float = 0.0,
    stop_price: float = 0.0,
    has_matching: Callable[..., bool] | None = None,
    error: str = "",
) -> ProtectionSnapshot:
    now = time.time()
    if error:
        return ProtectionSnapshot(
            state=UNKNOWN,
            orders=[],
            error=str(error)[:400],
            book_known=False,
            symbol=str(symbol or ""),
            checked_at=now,
        )
    reason = malformed_reason(open_orders, open_algo_orders)
    if reason:
        # A timeout on one endpoint does not invalidate positive evidence from
        # the other one.  Only accept it when the caller can strictly match the
        # stop to this position; an empty partial book remains UNKNOWN.
        protective: list[dict[str, Any]] = []
        for src in (open_orders, open_algo_orders):
            if not isinstance(src, list):
                continue
            for o in src:
                if isinstance(o, dict) and (protective_filter is None or protective_filter(o)):
                    protective.append(o)
        if protective and has_matching is not None:
            state = classify_orders(
                protective,
                symbol=symbol,
                side=side,
                position_side=position_side,
                quantity=quantity,
                stop_price=stop_price,
                has_matching=has_matching,
            )
            if state == KNOWN_PROTECTED:
                snap = ProtectionSnapshot(
                    state=state,
                    orders=protective,
                    error=reason,
                    book_known=False,
                    symbol=str(symbol or ""),
                    checked_at=now,
                )
                remember_known(symbol, snap)
                return snap
        return ProtectionSnapshot(
            state=UNKNOWN,
            orders=[],
            error=reason,
            book_known=False,
            symbol=str(symbol or ""),
            checked_at=now,
        )
    protective: list[dict[str, Any]] = []
    for src in (open_orders, open_algo_orders):
        for o in src:
            if not isinstance(o, dict):
                continue
            if protective_filter is None or protective_filter(o):
                protective.append(o)
    state = classify_orders(
        protective,
        symbol=symbol,
        side=side,
        position_side=position_side,
        quantity=quantity,
        stop_price=stop_price,
        has_matching=has_matching,
    )
    snap = ProtectionSnapshot(
        state=state,
        orders=protective,
        error="",
        book_known=True,
        symbol=str(symbol or ""),
        checked_at=now,
    )
    remember_known(symbol, snap)
    return snap


async def fetch_protection_snapshot(
    client: Any,
    symbol: str,
    *,
    get_open_orders: Callable | None = None,
    get_open_algo_orders: Callable | None = None,
    protective_filter: Callable[[dict[str, Any]], bool] | None = None,
    side: str = "",
    position_side: str = "",
    quantity: float = 0.0,
    stop_price: float = 0.0,
    has_matching: Callable[..., bool] | None = None,
) -> ProtectionSnapshot:
    """Fetch both books. Never convert a non-list into []."""
    sym = str(symbol or "").upper().strip()
    fetch_open = get_open_orders or getattr(client, "get_open_orders", None)
    fetch_algo = get_open_algo_orders or getattr(client, "get_open_algo_orders", None)
    if fetch_open is None or fetch_algo is None:
        return ProtectionSnapshot(state=UNKNOWN, error="CLIENT_MISSING_FETCH", symbol=sym, checked_at=time.time())
    try:
        open_orders = await fetch_open(sym)
        open_algo = await fetch_algo(sym)
    except Exception as e:
        return ProtectionSnapshot(
            state=UNKNOWN,
            error=f"{type(e).__name__}:{e}"[:400],
            symbol=sym,
            checked_at=time.time(),
        )
    return snapshot_from_payloads(
        open_orders,
        open_algo,
        symbol=sym,
        protective_filter=protective_filter,
        side=side,
        position_side=position_side,
        quantity=quantity,
        stop_price=stop_price,
        has_matching=has_matching,
    )


def may_write_stop_placed(snap: ProtectionSnapshot) -> bool:
    return snap.state == KNOWN_PROTECTED


def may_flatten_unprotected(snap: ProtectionSnapshot) -> bool:
    """Only a known-empty/invalid book may start the unprotected close path."""
    return snap.state in {KNOWN_UNPROTECTED, INVALID}


def order_algo_type(order: dict[str, Any] | None) -> str:
    if not isinstance(order, dict):
        return ""
    return str(
        order.get("type")
        or order.get("orderType")
        or order.get("algoType")
        or ""
    ).upper()


def is_take_profit_order(order: dict[str, Any] | None) -> bool:
    return order_algo_type(order) in _TP_TYPES


def is_stop_loss_order(order: dict[str, Any] | None) -> bool:
    if is_take_profit_order(order):
        return False
    t = order_algo_type(order)
    if t in _SL_TYPES:
        return True
    if not isinstance(order, dict):
        return False
    if t == "CONDITIONAL":
        try:
            trigger = float(order.get("stopPrice", order.get("triggerPrice", 0.0)) or 0.0)
        except (TypeError, ValueError):
            trigger = 0.0
        return trigger > 0
    return False


def protection_roles(orders: list[dict[str, Any]] | None) -> dict[str, list[dict[str, Any]]]:
    rows = [o for o in (orders or []) if isinstance(o, dict)]
    return {
        "sl": [o for o in rows if is_stop_loss_order(o)],
        "tp": [o for o in rows if is_take_profit_order(o)],
    }


def classify_protection_triplet(
    *,
    query_state: str,
    sl_present: bool = False,
    tp_present: bool = False,
    tp_rejected: bool = False,
) -> dict[str, str]:
    """SL, TP and query credibility are three facts. Do not collapse them."""
    q = str(query_state or UNKNOWN).upper()
    if q == UNKNOWN:
        sl = SL_UNKNOWN
        tp = TP_UNKNOWN if not tp_rejected else TP_REJECTED
    else:
        sl = SL_PRESENT if sl_present else SL_MISSING
        if tp_rejected:
            tp = TP_REJECTED
        elif tp_present:
            tp = TP_PRESENT
        else:
            tp = TP_MISSING
    return {"query": q, "sl": sl, "tp": tp}


def flatten_from_roles(*, query_state: str, sl_present: bool, tp_present: bool = False) -> tuple[bool, str]:
    """Profit-take reject is not a naked-stop. UNKNOWN is not confirmed missing."""
    roles = classify_protection_triplet(
        query_state=query_state,
        sl_present=sl_present,
        tp_present=tp_present,
    )
    if roles["query"] == UNKNOWN:
        return False, "QUERY_UNKNOWN"
    if roles["sl"] == SL_PRESENT:
        return False, "SL_PRESENT"
    if roles["sl"] == SL_MISSING:
        return True, "SL_CONFIRMED_MISSING"
    return False, "SL_UNKNOWN"


def unknown_past_deadline(symbol: str, *, now: float | None = None) -> bool:
    rec = last_known(symbol)
    ts = float(now if now is not None else time.time())
    if rec is None:
        return False
    last = float(rec.get("ts") or 0.0)
    if last <= 0:
        return False
    return (ts - last) >= unknown_deadline_s()
