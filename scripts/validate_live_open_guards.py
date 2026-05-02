from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.alpha_override import BTCDirectionManager
from engine.trader import EventType, Side, TradeEvent
from main_v5 import V5TradingAgent


@dataclass
class MockOrderResult:
    order_id: int = 1
    client_order_id: str = ""
    avg_price: float = 0.0
    executed_qty: float = 0.0
    error: str = ""


class MockClient:
    def __init__(self) -> None:
        self.stop_calls: list[dict] = []
        self.close_calls: list[dict] = []
        self.market_calls: list[dict] = []
        self.set_leverage_calls: list[dict] = []
        self.set_margin_type_calls: list[dict] = []

    async def place_stop_market_order(self, **kwargs):
        self.stop_calls.append(dict(kwargs))
        return MockOrderResult(order_id=9001, client_order_id=str(kwargs.get("client_order_id", "")), executed_qty=float(kwargs.get("quantity", 0.0) or 0.0))

    async def close_position(self, symbol, client_order_id=""):
        self.close_calls.append({"symbol": symbol, "client_order_id": client_order_id})
        return MockOrderResult(order_id=9002, client_order_id=client_order_id)

    async def place_market_order(self, *args, **kwargs):
        self.market_calls.append({"args": args, "kwargs": kwargs})
        return MockOrderResult(order_id=9003)

    async def set_leverage(self, symbol, leverage):
        self.set_leverage_calls.append({"symbol": symbol, "leverage": leverage})
        return {"symbol": symbol, "leverage": leverage}

    async def set_margin_type(self, symbol, margin_type="ISOLATED"):
        self.set_margin_type_calls.append({"symbol": symbol, "margin_type": margin_type})
        return {"symbol": symbol, "marginType": margin_type}

    async def get_position(self, symbol):
        return None

    async def get_open_orders(self, symbol):
        return []

    async def get_open_algo_orders(self, symbol):
        return []

    async def get_usdt_balance(self):
        return 1000.0

    async def get_exchange_info(self, symbol):
        return {"filters": []}

    async def cancel_all_orders(self, symbol):
        return None


class MockTrader:
    def __init__(self, coin: str, *, signal_tier: str = "S", symbol_bias: str = "FLAT") -> None:
        self.coin = coin
        self.signal_tier = signal_tier
        self._symbol_bias = symbol_bias
        self._cur_omega = 2.0
        self._cur_atr = 10.0
        self.atr_sl = 1.0
        self.cost_per_side = 0.0006
        self._bar_idx = 123
        self._position = None
        self._pending_signal_bar = -1
        self._pending_signal_side = None
        self.abort_open_called = 0
        self.force_flatten_called = 0
        self.confirm_flatten_complete_called = 0
        self.confirm_open_filled_calls: list[dict] = []

    def abort_open(self):
        self.abort_open_called += 1

    def force_flatten(self):
        self.force_flatten_called += 1
        self._position = None

    def confirm_flatten_complete(self):
        self.confirm_flatten_complete_called += 1

    def confirm_open_filled(self, *, entry_time: float, quantity: float):
        self.confirm_open_filled_calls.append({"entry_time": entry_time, "quantity": quantity})

    def set_actual_leverage(self, leverage: int):
        return None

    def get_symbol_bias(self):
        return self._symbol_bias

    def get_state(self):
        pos = None
        if self._position is not None:
            pos = {
                "side": str(getattr(self._position.side, "value", self._position.side) or ""),
                "entry_price": float(getattr(self._position, "entry_price", 0.0) or 0.0),
                "entry_qty": float(getattr(self._position, "position_qty", 0.0) or 0.0),
                "stop_loss": float(getattr(self._position, "stop_loss", 0.0) or 0.0),
            }
        return {"position": pos or {}, "indicators": {"omega": float(self._cur_omega or 0.0)}}


def make_evt(symbol: str, side: Side, *, omega: float = 2.0) -> TradeEvent:
    return TradeEvent(
        event=EventType.OPEN_LONG if side == Side.LONG else EventType.OPEN_SHORT,
        coin=symbol.replace("USDT", ""),
        timestamp="2026-04-27T12:00:00Z",
        bar_index=123,
        side=side,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=95.0 if side == Side.LONG else 105.0,
        risk_distance=5.0,
        atr_value=10.0,
        position_risk_pct=0.01,
        omega=omega,
    )


def set_btc_master(direction: str) -> None:
    state = BTCDirectionManager.get_instance()
    state.valid_bar_count = BTCDirectionManager.N_READY_BARS
    if direction == "MASTER_LONG":
        state.price = 102.0
        state.ema_50 = 101.0
        state.ema_200 = 100.0
    elif direction == "MASTER_SHORT":
        state.price = 98.0
        state.ema_50 = 99.0
        state.ema_200 = 100.0
    else:
        state.price = 100.0
        state.ema_50 = 100.0
        state.ema_200 = 100.0


async def test_btc_master_only() -> None:
    client = MockClient()
    trader = MockTrader("BTC", signal_tier="S")
    agent = V5TradingAgent("BTCUSDT", trader, client, dry_run=False)
    evt = make_evt("BTCUSDT", Side.LONG)
    await agent._handle_open(evt)
    assert trader.abort_open_called == 1, "BTC master only should abort open"
    assert not client.market_calls, "BTC master only should stop before market order"


async def test_open_allow_tiers() -> None:
    prev = os.environ.get("OPEN_ALLOW_TIERS")
    os.environ["OPEN_ALLOW_TIERS"] = "SA"
    try:
        client = MockClient()
        trader = MockTrader("ETH", signal_tier="B")
        agent = V5TradingAgent("ETHUSDT", trader, client, dry_run=False)
        evt = make_evt("ETHUSDT", Side.LONG)
        await agent._handle_open(evt)
        assert trader.abort_open_called == 1, "OPEN_ALLOW_TIERS should abort low-tier open"
        assert not client.market_calls, "Tier gate should stop before market order"
    finally:
        if prev is None:
            os.environ.pop("OPEN_ALLOW_TIERS", None)
        else:
            os.environ["OPEN_ALLOW_TIERS"] = prev


async def test_btc_master_gate_live_guard() -> None:
    client = MockClient()
    trader = MockTrader("ETH", signal_tier="S", symbol_bias="FLAT")
    agent = V5TradingAgent("ETHUSDT", trader, client, dry_run=False)
    evt = make_evt("ETHUSDT", Side.SHORT, omega=2.0)
    set_btc_master("MASTER_LONG")
    await agent._handle_open(evt)
    assert trader.abort_open_called == 1, "BTC master live guard should abort counter-trend short"
    assert not client.market_calls, "BTC master live guard should stop before market order"


async def test_orphan_adoption_restores_stop() -> None:
    client = MockClient()
    trader = MockTrader("ETH", signal_tier="S")
    agent = V5TradingAgent("ETHUSDT", trader, client, dry_run=False)
    exchange_pos = {
        "positionAmt": "2",
        "entryPrice": "100",
        "updateTime": "1710000000000",
        "unRealizedProfit": "3.5",
    }
    await agent._adopt_exchange_orphan_position(exchange_pos, protective_orders=[])
    assert trader._position is not None, "Orphan adoption should create local position"
    assert len(client.stop_calls) == 1, "Orphan adoption should restore one STOP_MARKET order"
    stop_call = client.stop_calls[0]
    assert stop_call.get("symbol") == "ETHUSDT", "Restored stop should target symbol"
    assert str(stop_call.get("position_side", "")).upper() == "LONG", "Restored stop should use LONG position side"


async def main() -> None:
    tests = [
        ("btc_master_only", test_btc_master_only),
        ("open_allow_tiers", test_open_allow_tiers),
        ("btc_master_gate_live_guard", test_btc_master_gate_live_guard),
        ("orphan_adoption_restores_stop", test_orphan_adoption_restores_stop),
    ]
    passed = 0
    for name, fn in tests:
        try:
            await fn()
            print(f"PASS {name}")
            passed += 1
        except AssertionError as e:
            print(f"FAIL {name}: {e}")
            raise
    print(f"PASS summary {passed}/{len(tests)}")


if __name__ == "__main__":
    asyncio.run(main())
