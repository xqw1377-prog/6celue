"""Fill identity: exchange trade_id / order_id must not double-count or drop.

Local ORDER_FILLED rows are an audit tape, not the wallet. Close the tape
against exchange fills without subtracting fees twice.
"""
from __future__ import annotations

import json
from typing import Any


def _as_dict(payload: Any) -> dict[str, Any]:
    if isinstance(payload, dict):
        return payload
    if isinstance(payload, str) and payload.strip():
        try:
            out = json.loads(payload)
        except Exception:
            return {}
        return out if isinstance(out, dict) else {}
    return {}


def _round_px(v: Any) -> str:
    try:
        return f"{float(v or 0.0):.8f}"
    except (TypeError, ValueError):
        return "0.00000000"


def fill_identity_key(
    *,
    symbol: str = "",
    order_id: int | str = 0,
    trade_id: str = "",
    fill_price: float = 0.0,
    fill_qty: float = 0.0,
    event: str = "ORDER_FILLED",
) -> str:
    ev = str(event or "").upper().strip()
    if ev != "ORDER_FILLED":
        return ""
    try:
        oid = int(order_id or 0)
    except (TypeError, ValueError):
        oid = 0
    if oid <= 0 and not str(trade_id or "").strip():
        return ""
    return "|".join(
        (
            str(symbol or "").upper().strip(),
            str(oid),
            str(trade_id or "").strip(),
            _round_px(fill_price),
            _round_px(fill_qty),
            ev,
        )
    )


def execution_fill_key(rec: dict[str, Any] | None) -> str:
    if not isinstance(rec, dict):
        return ""
    payload = _as_dict(rec.get("payload"))
    trade_id = str(payload.get("trade_id") or payload.get("id") or rec.get("trade_id") or "")
    return fill_identity_key(
        symbol=str(rec.get("symbol") or ""),
        order_id=rec.get("order_id") or 0,
        trade_id=trade_id,
        fill_price=float(rec.get("fill_price") or payload.get("fill_price") or 0.0),
        fill_qty=float(rec.get("fill_qty") or payload.get("fill_qty") or 0.0),
        event=str(rec.get("event") or ""),
    )


def is_duplicate_execution_event(
    existing: list[dict[str, Any]] | None,
    rec: dict[str, Any] | None,
    *,
    window: int = 400,
) -> bool:
    key = execution_fill_key(rec)
    if not key:
        return False
    rows = list(existing or [])
    if window > 0:
        rows = rows[-int(window) :]
    for prev in reversed(rows):
        if execution_fill_key(prev) == key:
            return True
    return False


def exchange_fill_key(row: dict[str, Any] | None) -> str:
    if not isinstance(row, dict):
        return ""
    return fill_identity_key(
        symbol=str(row.get("symbol") or ""),
        order_id=row.get("orderId") or row.get("order_id") or 0,
        trade_id=str(row.get("id") or row.get("trade_id") or row.get("tradeId") or ""),
        fill_price=float(row.get("price") or row.get("fill_price") or 0.0),
        fill_qty=float(row.get("qty") or row.get("fill_qty") or 0.0),
        event="ORDER_FILLED",
    )


def missing_exchange_fills(
    local_rows: list[dict[str, Any]] | None,
    exchange_rows: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    local_keys = {execution_fill_key(r) for r in (local_rows or [])}
    local_keys |= {exchange_fill_key(r) for r in (local_rows or [])}
    local_keys.discard("")
    missing: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in exchange_rows or []:
        key = exchange_fill_key(row)
        if not key or key in local_keys or key in seen:
            continue
        seen.add(key)
        missing.append(row)
    return missing


def _num(v: Any) -> float:
    try:
        return float(v or 0.0)
    except (TypeError, ValueError):
        return 0.0


def close_wallet_income(
    wallet: dict[str, Any] | None,
    income: dict[str, Any] | None,
    *,
    page_realized_net: float | None = None,
    tol: float = 0.05,
) -> dict[str, Any]:
    """One period: wallet delta = realized + commission + funding + transfer.

    Do not subtract commission again from page 已实现盈亏 (fee-net) or from
    income.realized_pnl (gross). Peak HWM drawdown is a different window.
    """
    w = wallet if isinstance(wallet, dict) else {}
    inc = income if isinstance(income, dict) else {}
    realized = _num(inc.get("realized_pnl"))
    commission = _num(inc.get("commission"))
    funding = _num(inc.get("funding"))
    transfer = _num(inc.get("transfer"))
    income_sum = realized + commission + funding + transfer
    wallet_delta = _num(w.get("wallet_delta"))
    gap = wallet_delta - income_sum
    page = None if page_realized_net is None else _num(page_realized_net)
    return {
        "wallet0": _num(w.get("wallet0")),
        "wallet1": _num(w.get("wallet1")),
        "wallet_delta": wallet_delta,
        "realized_pnl_gross": realized,
        "commission": commission,
        "funding": funding,
        "transfer": transfer,
        "income_sum": income_sum,
        "gap": gap,
        "closed": abs(gap) <= max(0.0, float(tol or 0.0)),
        "subtract_fees_again": False,
        "page_realized_net": page,
        "page_is_not_full_day": page is not None,
    }
