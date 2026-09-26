"""Close-ledger + omega confirm-bar regressions (audit P0)."""

from __future__ import annotations

import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from engine.live.helpers import (
    abort_tentative_paper_ghost,
    compute_pnl_usd,
    first_positive_qty,
    is_close_like_order,
    is_implausible_hist_sync_fill,
    is_max_stop_limit_error,
    is_tentative_paper_ghost,
    should_abort_unconfirmed_desync,
    should_include_user_trade_fill,
    snapshot_reports_position_open,
)
from engine.trader import Bar, EventType, Side, TradeEvent, V4LiveTrader

ROOT = Path(__file__).resolve().parents[1]


def test_first_positive_qty_skips_zeros():
    assert first_positive_qty(0, None, 0.0, 1.25, 9) == 1.25
    assert first_positive_qty(0, "x", -0.0) == 0.0


def test_compute_pnl_usd_long_short():
    assert compute_pnl_usd("BUY", 100.0, 90.0, 2.0) == -20.0
    assert compute_pnl_usd("SELL", 100.0, 90.0, 2.0) == 20.0
    assert compute_pnl_usd("LONG", 0.0, 90.0, 2.0) == 0.0


def test_implausible_hist_sync_rejects_hype_adl_100():
    # Demo ADL booked HYPE 74.16 → 100 and invented -74 U / -313%.
    assert is_implausible_hist_sync_fill(
        client_order_id="adl_autoclose",
        entry_price=74.165,
        exit_price=100.0,
        realized_pnl=0.0,
    )
    assert is_implausible_hist_sync_fill(
        client_order_id="adl_autoclose",
        entry_price=74.165,
        exit_price=100.0,
        realized_pnl=-74.66315,
    )
    assert is_implausible_hist_sync_fill(
        client_order_id="adl_autoclose",
        entry_price=0.0,
        exit_price=100.0,
        realized_pnl=0.0,
    )
    # Real nearby stop / ADL around mark is kept.
    assert not is_implausible_hist_sync_fill(
        client_order_id="V5S_HYPE_1_0002",
        entry_price=74.165,
        exit_price=78.375,
        realized_pnl=0.0,
    )
    assert not is_implausible_hist_sync_fill(
        client_order_id="adl_autoclose",
        entry_price=97.4,
        exit_price=100.0,
        realized_pnl=-5.7,
    )


def test_close_like_and_demo_zero_pnl_fills():
    stop = {"orderId": 11, "status": "FILLED", "type": "STOP_MARKET", "reduceOnly": True}
    open_mkt = {"orderId": 10, "status": "FILLED", "type": "MARKET", "reduceOnly": False}
    assert is_close_like_order(stop) is True
    assert is_close_like_order(open_mkt) is False
    assert is_close_like_order({"clientOrderId": "V5C_ETH_1_0001"}) is True

    close_ids = {11}
    assert should_include_user_trade_fill({"orderId": 11, "realizedPnl": 0}, close_ids) is True
    assert should_include_user_trade_fill({"orderId": 10, "realizedPnl": 0}, close_ids) is False
    assert should_include_user_trade_fill({"orderId": 10, "realizedPnl": -3.2}, close_ids) is True


def test_try_open_rejects_unavailable_omega():
    trader = V4LiveTrader.from_config(str(ROOT / "config" / "strategies" / "ena02_golden.json"), coin="ENA")
    trader._position = None
    trader._last_flatten_ts = 0.0
    trader._force_flatten_pending = False
    trader._pending_signal_side = Side.LONG
    trader._cur_atr = 0.05
    trader._bar_idx = 100
    trader._last_exit_bar = 0
    trader.cooldown = 0
    bar = Bar(timestamp="1700000000000", open=1.0, high=1.1, low=0.9, close=1.05, volume=10.0)

    trader._cur_omega = float("nan")
    assert trader._try_open(bar, Side.LONG) is None

    trader._cur_omega = 0.0
    assert trader._try_open(bar, Side.LONG) is None

    trader._cur_omega = 3.0
    evt = trader._try_open(bar, Side.LONG)
    assert evt is not None
    assert evt.event in {EventType.OPEN_LONG, EventType.OPEN_SHORT}
    assert evt.omega == 3.0


def test_local_close_uses_open_fill_qty_when_order_qty_zero():
    from engine.live.agent import V5TradingAgent

    trader = V4LiveTrader.from_config(str(ROOT / "config" / "strategies" / "ena02_golden.json"), coin="ENA")
    writer = SimpleNamespace(_state=SimpleNamespace(trades=[]))

    def _record(trade):
        writer._state.trades.append(trade)

    writer.record_trade = _record
    writer.flush = lambda: None

    agent = V5TradingAgent(
        "ENAUSDT",
        trader,
        MagicMock(),
        dry_run=True,
        state_writer=writer,
    )
    agent._last_order_qty = 0.0
    agent._last_open_fill_qty = 12.5
    agent._last_open_fill_price = 0.40
    agent._last_open_fill_ts = 1_700_000_000.0
    agent._last_open_client_order_id = "V5O_ENA_1_0001"
    agent._last_close_client_order_id = "V5C_ENA_1_0002"
    agent.state.entry_price = 0.40
    agent.state.last_price = 0.32

    evt = TradeEvent(
        event=EventType.CLOSE_STOP,
        coin="ENA",
        timestamp="1700000000000",
        bar_index=10,
        side=Side.LONG,
        entry_price=0.40,
        close_price=0.32,
        pnl_r=-1.0,
    )
    trade = agent._write_local_close_trade(
        evt,
        reason_map={"CLOSE_STOP": "止损平仓"},
        close_coid="V5C_ENA_1_0002",
        order_id=99,
    )
    assert trade is not None
    assert trade.quantity == 12.5
    assert math.isclose(trade.pnl_usd, (0.32 - 0.40) * 12.5)
    assert trade.close_client_order_id == "V5C_ENA_1_0002"
    assert trade.invalid_for_parity is False


@pytest.mark.asyncio
async def test_live_close_none_is_not_recorded_as_success():
    from engine.live.agent import V5TradingAgent

    trader = V4LiveTrader.from_config(str(ROOT / "config" / "strategies" / "ena02_golden.json"), coin="ENA")
    writer = SimpleNamespace(_state=SimpleNamespace(trades=[]))
    writer.record_trade = lambda trade: writer._state.trades.append(trade)
    writer.flush = lambda: None
    client = MagicMock()
    client.close_position = AsyncMock(return_value=None)
    agent = V5TradingAgent("ENAUSDT", trader, client, dry_run=False, state_writer=writer)
    agent._cancel_orders = AsyncMock()
    agent._reconcile_close_order_result = AsyncMock(return_value=None)
    agent.sync_position_from_exchange = AsyncMock()
    agent._record_execution_event = MagicMock()
    evt = TradeEvent(
        event=EventType.CLOSE_BTC_REVERSAL,
        coin="ENA",
        timestamp="1700000000000",
        bar_index=10,
        side=Side.LONG,
        entry_price=0.40,
        close_price=0.39,
        pnl_r=-0.2,
    )

    await agent._handle_close(evt)

    assert writer._state.trades == []
    agent.sync_position_from_exchange.assert_awaited_once()
    assert any(
        call.kwargs.get("event") == "CLOSE_ORDER_UNKNOWN"
        for call in agent._record_execution_event.call_args_list
    )


def test_max_stop_limit_error_and_inflight_desync_guard():
    assert is_max_stop_limit_error("[-4045] Reach max stop order limit.")
    assert not is_max_stop_limit_error("timeout")
    assert should_abort_unconfirmed_desync(
        local_confirmed=False,
        has_position_obj=True,
        inflight_open=False,
        reserved=False,
        unconfirmed_age_s=400.0,
        grace_s=90.0,
    )
    assert not should_abort_unconfirmed_desync(
        local_confirmed=False,
        has_position_obj=True,
        inflight_open=True,
        reserved=False,
        unconfirmed_age_s=20.0,
        grace_s=90.0,
    )
    assert not should_abort_unconfirmed_desync(
        local_confirmed=False,
        has_position_obj=True,
        inflight_open=False,
        reserved=True,
        unconfirmed_age_s=20.0,
        grace_s=90.0,
    )
    assert not should_abort_unconfirmed_desync(
        local_confirmed=False,
        has_position_obj=True,
        inflight_open=False,
        reserved=False,
        unconfirmed_age_s=20.0,
        grace_s=90.0,
    )


def test_tentative_paper_ghost_is_not_a_position():
    trader = SimpleNamespace(
        _position=SimpleNamespace(confirmed=False, position_qty=0.0),
        abort_open=lambda: setattr(trader, "_position", None),
    )
    agent = SimpleNamespace(
        symbol="TIAUSDT",
        trader=trader,
        state=SimpleNamespace(position_open=True, entry_price=0.42, unrealized_pnl=0.0),
    )
    assert is_tentative_paper_ghost(agent) is True
    assert abort_tentative_paper_ghost(agent) is True
    assert trader._position is None
    assert agent.state.position_open is False
    assert snapshot_reports_position_open(
        local_open=True,
        v5_position={"confirmed": False, "position_qty": 0.0, "entry_qty": 0.0},
        exchange_open=False,
        exchange_qty=0.0,
    ) is False
    assert snapshot_reports_position_open(
        local_open=True,
        v5_position={"confirmed": True, "position_qty": 1.25},
        exchange_open=False,
        exchange_qty=0.0,
    ) is True
    assert snapshot_reports_position_open(
        local_open=False,
        v5_position=None,
        exchange_open=True,
        exchange_qty=2.0,
    ) is True
