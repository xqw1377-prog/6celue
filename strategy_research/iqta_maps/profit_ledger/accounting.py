"""Pure PnL accounting cases. No I/O, no live imports."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from strategy_research.iqta_maps.profit_ledger.dedupe import exchange_income_row_key

STRATEGY_INCOME_TYPES = frozenset({"REALIZED_PNL", "COMMISSION", "FUNDING_FEE"})
NON_STRATEGY_TYPES = frozenset({"TRANSFER", "WELCOME_BONUS", "INTERNAL_TRANSFER"})
REBATE_TYPES = frozenset({"REFERRAL", "COMMISSION_REBATE", "REALIZED_PNL_REBATE", "API_REBATE"})
UNKNOWN = "UNKNOWN"


def classify_income_type(typ: str) -> str:
    t = str(typ or "").upper()
    if t in STRATEGY_INCOME_TYPES:
        return "STRATEGY"
    if t in REBATE_TYPES:
        return "REBATE"
    if t in NON_STRATEGY_TYPES or "TRANSFER" in t:
        return "TRANSFER_NOT_STRATEGY"
    if not t:
        return "UNTYPED"
    return "OTHER"


def dedupe_cashflows(rows: list[dict[str, Any]], *, account_scope: str = "default") -> tuple[list[dict[str, Any]], int]:
    """Return unique rows and count of dropped duplicates."""
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    dropped = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = exchange_income_row_key(row, account_scope=account_scope)
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        out.append(row)
    return out, dropped


def merge_fee_once(
    *,
    book_commission_rows: list[dict[str, Any]],
    wallet_commission_rows: list[dict[str, Any]],
    account_scope: str = "default",
) -> tuple[float, int]:
    """Same commission id in book and wallet is counted once."""
    merged, dropped = dedupe_cashflows(
        list(book_commission_rows) + list(wallet_commission_rows),
        account_scope=account_scope,
    )
    total = 0.0
    for r in merged:
        total += float(r.get("amount") or r.get("commission") or 0.0)
    return total, dropped


@dataclass
class LotState:
    lifecycle_id: str
    qty: float = 0.0
    cost_usd: float = 0.0
    realized_usd: float = 0.0
    fee_usd: float = 0.0
    cost_known: bool = True
    notes: list[str] = field(default_factory=list)

    @property
    def avg_cost(self) -> float | None:
        if not self.cost_known or self.qty <= 1e-12:
            return None
        return self.cost_usd / self.qty


def apply_open(lot: LotState, *, qty: float, price: float, fee: float = 0.0) -> LotState:
    q = float(qty)
    if q <= 0:
        return lot
    if not lot.cost_known:
        lot.notes.append("open_ignored_cost_unknown")
        return lot
    lot.qty += q
    lot.cost_usd += q * float(price) + float(fee)
    lot.fee_usd += float(fee)
    return lot


def apply_close(lot: LotState, *, qty: float, price: float, fee: float = 0.0, side: str = "LONG") -> LotState:
    """Allocate cost and fees by closed quantity. Conserves remaining cost."""
    q = min(float(qty), lot.qty)
    if q <= 0:
        return lot
    if not lot.cost_known:
        lot.notes.append("close_realized_unknown")
        return lot
    avg = lot.cost_usd / lot.qty
    allocated_cost = avg * q
    allocated_fee_open = (lot.fee_usd / lot.qty) * q if lot.qty > 0 else 0.0
    proceeds = q * float(price)
    sd = str(side or "LONG").upper()
    if sd in {"SHORT", "SELL"}:
        gross = allocated_cost - proceeds
    else:
        gross = proceeds - allocated_cost
    lot.realized_usd += gross - float(fee)
    lot.qty -= q
    lot.cost_usd -= allocated_cost
    lot.fee_usd -= allocated_fee_open
    lot.fee_usd += float(fee)
    if lot.qty <= 1e-12:
        lot.qty = 0.0
        lot.cost_usd = 0.0
    return lot


def adopted_unknown_cost(*, lifecycle_id: str, adopt_price: float, qty: float) -> LotState:
    """Restart-adopted lot: do not substitute adopt price for original cost."""
    del adopt_price
    return LotState(
        lifecycle_id=lifecycle_id,
        qty=float(qty),
        cost_usd=0.0,
        cost_known=False,
        notes=["adopted_cost_unknown", "do_not_use_adopt_price_as_entry"],
    )


def period_total_usd(*, realized_net: float | None, upnl_start: float | None, upnl_end: float | None) -> float | None:
    if realized_net is None or upnl_start is None or upnl_end is None:
        return None
    return float(realized_net) + (float(upnl_end) - float(upnl_start))


def pnl_r(*, pnl_usd: float | None, initial_risk_usd: float | None) -> float | str:
    if pnl_usd is None or initial_risk_usd is None:
        return UNKNOWN
    risk = float(initial_risk_usd)
    if risk <= 1e-12:
        return UNKNOWN
    return float(pnl_usd) / risk


def split_unallocated(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], float]:
    allocated: list[dict[str, Any]] = []
    unallocated: list[dict[str, Any]] = []
    unallocated_usd = 0.0
    for row in rows:
        typ = classify_income_type(str(row.get("income_type") or row.get("type") or ""))
        sym = str(row.get("symbol") or "").upper().strip()
        amt = float(row.get("amount") or row.get("realized") or 0.0)
        if typ == "TRANSFER_NOT_STRATEGY" or not sym or sym in {"_", "UNALLOCATED"}:
            unallocated.append(row)
            if typ != "TRANSFER_NOT_STRATEGY":
                unallocated_usd += amt
            continue
        allocated.append(row)
    return allocated, unallocated, unallocated_usd


def coerce_amount(value: Any, *, source_present: bool) -> float | None:
    """Missing source must stay None — never fill 0.0 to fake completeness."""
    if not source_present or value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
