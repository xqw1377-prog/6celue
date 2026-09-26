"""Tests for pre-open exchange position cache fallback."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from dashboard.state import AccountBalance, ExchangePosition
from engine.live.exchange_position_guard import (
    cached_position_dict,
    exchange_positions_book_trustworthy,
    resolve_exchange_position_for_open,
    symbol_absent_means_flat,
)


def _state(*, positions: dict | None = None, sync_ok: bool = True) -> SimpleNamespace:
    bal = AccountBalance(timestamp=__import__("time").time(), sync_ok=sync_ok)
    st = SimpleNamespace(exchange_positions=positions or {}, balance=bal)
    from engine.live.position_caps import mark_positions_authoritative, mark_positions_unknown
    if sync_ok:
        mark_positions_authoritative(type("SW", (), {"_state": st})())
        st.positions_book_status = "AUTHORITATIVE"
    else:
        mark_positions_unknown("test_no_sync", type("SW", (), {"_state": st})())
        st.positions_book_status = "POSITIONS_UNKNOWN"
    return st


def test_symbol_absent_means_flat_when_book_has_other_positions():
    st = _state(
        positions={
            "AAVEUSDT": ExchangePosition(symbol="AAVEUSDT", side="BUY", quantity=1.0, update_time=__import__("time").time()),
        }
    )
    assert symbol_absent_means_flat(st, "XRPUSDT") is True
    assert symbol_absent_means_flat(st, "AAVEUSDT") is False


def test_cached_position_dict_signed_qty():
    st = _state(
        positions={
            "XRPUSDT": ExchangePosition(
                symbol="XRPUSDT",
                side="BUY",
                quantity=12.5,
                entry_price=1.45,
                unrealized_pnl=0.2,
                update_time=__import__("time").time(),
            )
        }
    )
    row = cached_position_dict(st, "XRPUSDT")
    assert row is not None
    assert row["positionAmt"] == 12.5
    assert row["entryPrice"] == 1.45


@pytest.mark.asyncio
async def test_resolve_uses_cache_flat_without_api(monkeypatch):
    now = __import__("time").time()
    st = _state(
        positions={
            "AAVEUSDT": ExchangePosition(symbol="AAVEUSDT", side="BUY", quantity=1.0, update_time=now),
        }
    )
    sw = SimpleNamespace(_state=st)

    class _Client:
        async def get_position(self, symbol: str):
            raise AssertionError("API should not be called on cache_flat fast path")

    monkeypatch.setenv("V5_OPEN_GUARD_USE_POSITION_CACHE", "1")
    pos, src = await resolve_exchange_position_for_open(
        _Client(),
        symbol="XRPUSDT",
        state_writer=sw,
    )
    assert pos is None
    assert src == "cache_flat"


@pytest.mark.asyncio
async def test_resolve_cache_flat_skips_api_when_book_populated(monkeypatch):
    now = __import__("time").time()
    st = _state(
        positions={
            "AAVEUSDT": ExchangePosition(symbol="AAVEUSDT", side="BUY", quantity=2.0, update_time=now),
        }
    )
    sw = SimpleNamespace(_state=st)

    class _Client:
        def __init__(self):
            self.calls = 0

        async def get_position(self, symbol: str):
            self.calls += 1
            raise TimeoutError()

    monkeypatch.setenv("V5_OPEN_GUARD_USE_POSITION_CACHE", "1")
    client = _Client()
    pos, src = await resolve_exchange_position_for_open(
        client,
        symbol="XRPUSDT",
        state_writer=sw,
    )
    assert pos is None
    assert src == "cache_flat"
    assert client.calls == 0


@pytest.mark.asyncio
async def test_resolve_raises_when_cache_unavailable_and_api_fails(monkeypatch):
    st = _state(positions={}, sync_ok=False)
    sw = SimpleNamespace(_state=st)

    class _Client:
        async def get_position(self, symbol: str):
            raise TimeoutError("api down")

    monkeypatch.setenv("V5_OPEN_GUARD_USE_POSITION_CACHE", "1")
    monkeypatch.setenv("V5_OPEN_GUARD_POSITION_RETRIES", "1")
    with pytest.raises(TimeoutError):
        await resolve_exchange_position_for_open(
            _Client(),
            symbol="XRPUSDT",
            state_writer=sw,
        )


def test_book_not_trustworthy_without_sync():
    st = _state(positions={}, sync_ok=False)
    assert exchange_positions_book_trustworthy(st, max_age_s=900.0) is False


@pytest.mark.asyncio
async def test_api_fail_is_unknown_not_flat(monkeypatch):
    st = _state(positions={}, sync_ok=False)
    sw = SimpleNamespace(_state=st)

    class _Client:
        async def get_position(self, symbol: str):
            raise TimeoutError("api down")

    monkeypatch.setenv("V5_OPEN_GUARD_USE_POSITION_CACHE", "1")
    monkeypatch.setenv("V5_OPEN_GUARD_POSITION_RETRIES", "1")
    with pytest.raises(TimeoutError):
        await resolve_exchange_position_for_open(_Client(), symbol="OPUSDT", state_writer=sw)
