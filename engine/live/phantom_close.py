"""Reconstruct an exchange-side close from userTrades / REALIZED_PNL.

STOP_MARKET fills never show up as local ORDER_FILLED. When the authoritative
position book is flat, this module turns fill/income evidence into a verified
close (learning loop) instead of a silent phantom clear.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from engine.exchange_trade_book import BOOK_NAME
from engine.live.helpers import pnl_from_exchange_fills


@dataclass
class CloseEvidence:
    realized_pnl: float = 0.0
    fee_usd: float = 0.0
    qty: float = 0.0
    exit_price: float = 0.0
    order_id: int = 0
    client_order_id: str = ""
    fill_ts: float = 0.0
    source: str = ""
    exit_reason: str = "CLOSE_STOP"
    exit_reason_cn: str = "交易所止损"
    pnl_known: bool = False
    fills: list[dict[str, Any]] = field(default_factory=list)

    @property
    def filled_event_reason(self) -> str:
        er = str(self.exit_reason or "")
        if er == "CLOSE_HERMES_STOPLOSS":
            return "market_close:HERMES_STOPLOSS"
        if er == "CLOSE_HERMES_TAKEPROFIT":
            return "market_close:HERMES_TAKEPROFIT"
        if er == "CLOSE_STOP":
            return "market_close:EXCHANGE_STOP"
        return "market_close:EXCHANGE_FILL"


HERMES_CLOSE_CN = {
    "CLOSE_HERMES_STOPLOSS": "hermes_stoploss",
    "CLOSE_HERMES_TAKEPROFIT": "hermes_takeprofit",
}


def apply_strategy_close_label(ev: CloseEvidence, pending_event: str) -> CloseEvidence:
    """Keep Hermes (or other strategy) close reason when fill reconstruct races ACK."""
    pe = str(pending_event or "").strip()
    if pe in HERMES_CLOSE_CN:
        ev.exit_reason = pe
        ev.exit_reason_cn = HERMES_CLOSE_CN[pe]
    return ev


def _f(v: Any, default: float = 0.0) -> float:
    try:
        return float(v if v is not None else default)
    except (TypeError, ValueError):
        return float(default)


def _ts_s(raw: Any) -> float:
    t = _f(raw, 0.0)
    if t > 1e12:
        t /= 1000.0
    return t


def closing_side(local_side: str) -> str:
    s = str(local_side or "").upper().strip()
    if s in {"LONG", "BUY"}:
        return "SELL"
    if s in {"SHORT", "SELL"}:
        return "BUY"
    return ""


def is_reducing_fill(trade: dict[str, Any], local_side: str) -> bool:
    if not isinstance(trade, dict):
        return False
    want = closing_side(local_side)
    side = str(trade.get("side") or "").upper()
    realized = _f(trade.get("realizedPnl"))
    if abs(realized) > 1e-12:
        if want and side and side != want:
            return False
        return True
    if want and side == want:
        reduce_only = trade.get("reduceOnly")
        if reduce_only is True or str(reduce_only or "").strip().lower() in {"true", "1", "yes"}:
            return True
        close_pos = trade.get("closePosition")
        if close_pos is True or str(close_pos or "").strip().lower() in {"true", "1", "yes"}:
            return True
    return False


def select_close_fills(
    trades: list[dict[str, Any]] | None,
    *,
    local_side: str,
    entry_ts: float,
    local_qty: float = 0.0,
    now_ts: float = 0.0,
    lookback_s: float = 72 * 3600.0,
) -> list[dict[str, Any]]:
    """Fills that close `local_side` after entry. Empty list is 'no evidence', not error."""
    if not isinstance(trades, list):
        return []
    entry = _ts_s(entry_ts)
    now = _ts_s(now_ts) if now_ts else 0.0
    out: list[dict[str, Any]] = []
    cap = abs(_f(local_qty)) * 1.05 if abs(_f(local_qty)) > 1e-12 else 0.0
    covered = 0.0
    rows = sorted(trades, key=lambda r: int(r.get("time") or r.get("timestamp") or 0) if isinstance(r, dict) else 0)
    for t in rows:
        if not isinstance(t, dict):
            continue
        ts = _ts_s(t.get("time") or t.get("timestamp") or t.get("ts"))
        if entry > 0 and ts + 2.0 < entry:
            continue
        if now > 0 and lookback_s > 0 and ts < now - lookback_s:
            continue
        if not is_reducing_fill(t, local_side):
            continue
        out.append(t)
        covered += abs(_f(t.get("qty") or t.get("quantity")))
        if cap > 0 and covered >= cap:
            break
    return out


def evidence_from_fills(fills: list[dict[str, Any]], *, local_qty: float = 0.0) -> CloseEvidence | None:
    if not fills:
        return None
    realized, fee, qty, vwap = pnl_from_exchange_fills(fills)
    last = fills[-1]
    oid = 0
    try:
        oid = int(last.get("orderId") or last.get("order_id") or 0)
    except (TypeError, ValueError):
        oid = 0
    coid = str(last.get("clientOrderId") or last.get("clientAlgoId") or "")
    fill_ts = _ts_s(last.get("time") or last.get("timestamp"))
    if qty <= 1e-12:
        qty = abs(_f(local_qty))
    from engine.live.protection_sm import exit_reason_cn_from_link

    reason = "CLOSE_STOP" if realized < 0 else "CLOSE_TRAIL"
    cn = exit_reason_cn_from_link("", coid)
    return CloseEvidence(
        realized_pnl=float(realized),
        fee_usd=float(fee),
        qty=float(qty),
        exit_price=float(vwap),
        order_id=oid,
        client_order_id=coid,
        fill_ts=fill_ts,
        source="USER_TRADES",
        exit_reason=reason,
        exit_reason_cn=cn,
        pnl_known=True,
        fills=list(fills),
    )


def evidence_from_income(
    rows: list[dict[str, Any]] | None,
    *,
    symbol: str,
    entry_ts: float,
    local_qty: float = 0.0,
    now_ts: float = 0.0,
    lookback_s: float = 72 * 3600.0,
) -> CloseEvidence | None:
    if not isinstance(rows, list) or not rows:
        return None
    want = str(symbol or "").upper().strip()
    entry = _ts_s(entry_ts)
    now = _ts_s(now_ts) if now_ts else 0.0
    matched: list[dict[str, Any]] = []
    total = 0.0
    last_ts = 0.0
    last_id = ""
    for r in rows:
        if not isinstance(r, dict):
            continue
        if str(r.get("symbol") or "").upper().strip() != want:
            continue
        ts = _ts_s(r.get("ts") or r.get("time") or r.get("timestamp"))
        if entry > 0 and ts + 2.0 < entry:
            continue
        if now > 0 and lookback_s > 0 and ts < now - lookback_s:
            continue
        amt = _f(r.get("realized") if r.get("realized") is not None else r.get("amount"))
        total += amt
        matched.append(r)
        if ts >= last_ts:
            last_ts = ts
            last_id = str(r.get("trade_id") or r.get("info") or "")
    if not matched:
        return None
    reason = "CLOSE_STOP" if total < 0 else "CLOSE_TRAIL"
    cn = "已平仓／原因待核对"
    return CloseEvidence(
        realized_pnl=float(total),
        fee_usd=0.0,
        qty=abs(_f(local_qty)),
        exit_price=0.0,
        order_id=0,
        client_order_id=last_id,
        fill_ts=last_ts,
        source="EXCHANGE_INCOME",
        exit_reason=reason,
        exit_reason_cn=cn,
        pnl_known=True,
        fills=matched,
    )


def unknown_close(*, local_qty: float = 0.0, entry_price: float = 0.0) -> CloseEvidence:
    return CloseEvidence(
        realized_pnl=0.0,
        fee_usd=0.0,
        qty=abs(_f(local_qty)),
        exit_price=float(entry_price or 0.0),
        source="NO_FILL_EVIDENCE",
        exit_reason="PHANTOM_FLAT",
        exit_reason_cn="交易所已平(损益未知)",
        pnl_known=False,
    )


def load_income_rows(state_dir: Path | str, symbol: str) -> list[dict[str, Any]]:
    path = Path(state_dir) / BOOK_NAME
    if not path.exists():
        return []
    want = str(symbol or "").upper().strip()
    out: list[dict[str, Any]] = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and str(obj.get("symbol") or "").upper() == want:
            out.append(obj)
    return out


def reconstruct(
    *,
    fills: list[dict[str, Any]] | None,
    fills_fetch_ok: bool,
    income_rows: list[dict[str, Any]] | None,
    symbol: str,
    local_side: str,
    entry_ts: float,
    local_qty: float,
    now_ts: float = 0.0,
) -> tuple[CloseEvidence | None, bool]:
    """Return (evidence, held). held=True means do not locally declare closed."""
    if not fills_fetch_ok:
        return None, True
    picked = select_close_fills(
        fills or [],
        local_side=local_side,
        entry_ts=entry_ts,
        local_qty=local_qty,
        now_ts=now_ts,
    )
    ev = evidence_from_fills(picked, local_qty=local_qty)
    if ev is not None:
        return ev, False
    ev = evidence_from_income(
        income_rows,
        symbol=symbol,
        entry_ts=entry_ts,
        local_qty=local_qty,
        now_ts=now_ts,
    )
    if ev is not None:
        return ev, False
    # No close fills and no income: the book may be stale (just filled) or
    # a true phantom. Never declare local-flat without evidence — that
    # stamped LOCAL_CLOSED, hid live FET, and cancelled its stop.
    return None, True
