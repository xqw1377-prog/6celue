"""测试夹具。全部是 synthetic_example，不能当成实盘样本。"""

from __future__ import annotations

BASE = 1_795_000_000_000
DUR = 180_000
SAMPLE = "synthetic_example"


def close_ts(index: int, duration: int = DUR) -> int:
    return BASE + (index + 1) * duration


def open_ts(index: int, duration: int = DUR) -> int:
    return BASE + index * duration


def bar(
    index: int,
    open_: float,
    high: float,
    low: float,
    close: float,
    symbol: str = "BTCUSDT",
    *,
    duration: int = DUR,
    sample_role: str | None = SAMPLE,
    quality: str | None = None,
    event_id: str | None = None,
) -> dict:
    raw = {
        "event_id": event_id or f"bar-{symbol}-{index}-{duration}",
        "event_type": "market_bar",
        "symbol": symbol,
        "ts_ms": close_ts(index, duration),
        "open_ts_ms": open_ts(index, duration),
        "close_ts_ms": close_ts(index, duration),
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "closed": True,
    }
    if sample_role:
        raw["sample_role"] = sample_role
    if quality:
        raw["quality"] = quality
    return raw


def unit_bar(index: int, price: float = 100.0, symbol: str = "BTCUSDT", **kw) -> dict:
    return bar(index, price, price + 0.5, price - 0.5, price, symbol, **kw)


def entry(
    position_id: str,
    ts_ms: int,
    *,
    price: float = 100.0,
    qty: float = 1.0,
    side: str = "LONG",
    symbol: str = "BTCUSDT",
    source: str = "system",
    fee: float | None = 0.05,
    hard_stop: float | None = 90.0,
    favorable_level: float | None = None,
    sample_role: str | None = SAMPLE,
) -> dict:
    raw = {
        "event_id": f"entry-{position_id}",
        "event_type": "entry",
        "position_id": position_id,
        "symbol": symbol,
        "side": side,
        "ts_ms": ts_ms,
        "price": price,
        "qty": qty,
        "source": source,
        "hard_stop": hard_stop,
    }
    if fee is not None:
        raw["fee_usd"] = fee
    if favorable_level is not None:
        raw["favorable_level"] = favorable_level
    if sample_role:
        raw["sample_role"] = sample_role
    return raw


def exit_fill(
    position_id: str,
    ts_ms: int,
    price: float,
    *,
    qty: float = 1.0,
    side: str = "LONG",
    symbol: str = "BTCUSDT",
    source: str = "system",
    fee: float | None = 0.04,
    sample_role: str | None = SAMPLE,
    decision_basis: str | None = None,
    realized_pnl_usd: float | None = None,
    exit_reason: str = "",
) -> dict:
    raw = {
        "event_id": f"exit-{position_id}-{ts_ms}",
        "event_type": "exit",
        "position_id": position_id,
        "symbol": symbol,
        "side": side,
        "ts_ms": ts_ms,
        "price": price,
        "qty": qty,
        "source": source,
        "exit_reason": exit_reason,
    }
    if fee is not None:
        raw["fee_usd"] = fee
    if sample_role:
        raw["sample_role"] = sample_role
    if decision_basis:
        raw["decision_basis"] = decision_basis
    if realized_pnl_usd is not None:
        raw["realized_pnl_usd"] = realized_pnl_usd
    return raw


def funding(position_id: str, ts_ms: int, cash: float, symbol: str = "BTCUSDT", sample_role: str | None = SAMPLE) -> dict:
    raw = {
        "event_id": f"funding-{position_id}-{ts_ms}",
        "event_type": "funding",
        "position_id": position_id,
        "symbol": symbol,
        "ts_ms": ts_ms,
        "cash_usd": cash,
    }
    if sample_role:
        raw["sample_role"] = sample_role
    return raw


def engine_sort(events: list[dict]) -> list[dict]:
    priority = {"market_bar": 0, "funding": 1, "entry": 2, "exit": 3}
    return sorted(
        events,
        key=lambda ev: (
            ev.get("ts_ms") or 0,
            priority.get(ev.get("event_type"), 9),
            ev.get("seq") or 0,
            ev.get("event_id") or "",
        ),
    )
