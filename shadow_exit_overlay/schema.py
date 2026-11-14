"""脱敏事件解析。无法识别的字段不会被当成价格或成交。"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

EVENT_TYPES = {"entry", "exit", "market_bar", "funding"}
SOURCES = {"system", "manual", "external", "unknown"}
SIDES = {"LONG", "SHORT"}
# 同一时间戳上先见行情，再资金费，再开仓，再平仓。
TYPE_PRIORITY = {"market_bar": 0, "funding": 1, "entry": 2, "exit": 3}
_MS_FLOOR = 10_000_000_000


@dataclass
class Event:
    event_id: str
    event_type: str
    ts_ms: int
    symbol: str
    seq: int = 0
    sample_role: str | None = None
    source: str = "unknown"
    position_id: str = ""
    side: str = ""
    price: float | None = None
    qty: float | None = None
    fee_usd: float | None = None
    realized_pnl_usd: float | None = None
    hard_stop: float | None = None
    favorable_level: float | None = None
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None
    open_ts_ms: int | None = None
    close_ts_ms: int | None = None
    closed: bool | None = None
    quality: str = ""
    cash_usd: float | None = None
    exit_reason: str = ""
    decision_basis: str = ""
    decision_ts_ms: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def sort_key(self) -> tuple:
        return (self.ts_ms, TYPE_PRIORITY.get(self.event_type, 9), self.seq, self.event_id)


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out):
        return None
    return out


def _int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    try:
        if isinstance(value, float) and not value.is_integer():
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_event(raw: Any) -> tuple[Event | None, str | None]:
    if not isinstance(raw, dict):
        return None, "not_object"
    event_id = str(raw.get("event_id") or "").strip()
    if not event_id:
        return None, "missing_event_id"
    event_type = str(raw.get("event_type") or "").strip()
    if event_type not in EVENT_TYPES:
        return None, "unsupported_event_type"
    ts_ms = _int(raw.get("ts_ms"))
    if ts_ms is None:
        return None, "missing_ts_ms"
    if ts_ms < _MS_FLOOR:
        return None, "ts_not_milliseconds"
    symbol = str(raw.get("symbol") or "").strip().upper()
    if not symbol:
        return None, "missing_symbol"
    role = raw.get("sample_role")
    sample_role = str(role).strip() if role else None
    seq = _int(raw.get("seq")) or 0
    source = str(raw.get("source") or "unknown").strip().lower()
    if source not in SOURCES:
        source = "unknown"
        unrecognized = True
    else:
        unrecognized = False
    ev = Event(
        event_id=event_id,
        event_type=event_type,
        ts_ms=ts_ms,
        symbol=symbol,
        seq=seq,
        sample_role=sample_role,
        source=source,
        position_id=str(raw.get("position_id") or "").strip(),
        side=str(raw.get("side") or "").strip().upper(),
        price=_num(raw.get("price")),
        qty=_num(raw.get("qty")),
        fee_usd=_num(raw.get("fee_usd")) if "fee_usd" in raw else None,
        realized_pnl_usd=_num(raw.get("realized_pnl_usd")) if "realized_pnl_usd" in raw else None,
        hard_stop=_num(raw.get("hard_stop")) if "hard_stop" in raw else None,
        favorable_level=_num(raw.get("favorable_level")) if "favorable_level" in raw else None,
        open=_num(raw.get("open")),
        high=_num(raw.get("high")),
        low=_num(raw.get("low")),
        close=_num(raw.get("close")),
        open_ts_ms=_int(raw.get("open_ts_ms")),
        close_ts_ms=_int(raw.get("close_ts_ms")),
        closed=raw.get("closed") if isinstance(raw.get("closed"), bool) else None,
        quality=str(raw.get("quality") or "").strip().lower(),
        cash_usd=_num(raw.get("cash_usd")) if "cash_usd" in raw else None,
        exit_reason=str(raw.get("exit_reason") or ""),
        decision_basis=str(raw.get("decision_basis") or "").strip().lower(),
        decision_ts_ms=_int(raw.get("decision_ts_ms")),
        raw=raw,
    )
    err = _validate(ev)
    if err:
        return None, err
    if unrecognized:
        ev.quality = ev.quality or "source_unrecognized"
    return ev, None


def _validate(ev: Event) -> str | None:
    if ev.event_type == "market_bar":
        if ev.closed is not True:
            return None  # 未收盘 K 由状态机显式忽略，不算格式错误
        for name in ("open", "high", "low", "close", "open_ts_ms", "close_ts_ms"):
            if getattr(ev, name) is None:
                return "incomplete_bar"
        assert ev.open is not None and ev.high is not None
        assert ev.low is not None and ev.close is not None
        assert ev.open_ts_ms is not None and ev.close_ts_ms is not None
        if ev.close_ts_ms != ev.ts_ms:
            return "bar_ts_not_close_ts"
        if ev.close_ts_ms <= ev.open_ts_ms:
            return "bar_time_not_increasing"
        if min(ev.open, ev.high, ev.low, ev.close) <= 0:
            return "nonpositive_price"
        if ev.high + 1e-12 < max(ev.open, ev.close) or ev.low - 1e-12 > min(ev.open, ev.close):
            return "invalid_ohlc"
        if ev.high + 1e-12 < ev.low:
            return "invalid_ohlc"
        return None
    if ev.event_type == "funding":
        if not ev.position_id:
            return "funding_unattributed"
        if ev.cash_usd is None:
            return "funding_cash_missing"
        return None
    if ev.side not in SIDES:
        return "bad_side"
    if not ev.position_id:
        return "missing_position_id"
    if ev.price is None or ev.price <= 0:
        return "bad_price"
    if ev.qty is None or ev.qty == 0:
        return "bad_qty"
    if ev.event_type == "entry" and ev.hard_stop is not None and ev.hard_stop <= 0:
        return "bad_hard_stop"
    return None
