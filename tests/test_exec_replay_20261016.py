"""Replay of the 2026-10-16 stop fills (AAVE / ETH / SOL) from real exchange records."""
from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path

import pytest

from engine.live import portfolio_risk_budget as prb
from engine.live import protection_sm as psm

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "analysis" / "exec_replay" / "fixtures_20261016_stop_fills.json"
HARNESS = ROOT / "analysis" / "exec_replay" / "replay_exec_chain.py"

pytestmark = pytest.mark.skipif(not FIXTURES.exists(), reason="replay fixtures not present")


@pytest.fixture(scope="module")
def harness():
    spec = importlib.util.spec_from_file_location("replay_exec_chain", HARNESS)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(autouse=True)
def _no_intents(monkeypatch):
    prb.reset_for_tests()
    monkeypatch.setattr(prb, "_intent_inflight", lambda sym, now: False)
    yield
    prb.reset_for_tests()


def _cases():
    return json.loads(FIXTURES.read_text(encoding="utf-8"))["cases"] if FIXTURES.exists() else []


@pytest.mark.parametrize("variant", ["stale_book", "flat_same_pass", "query_down", "control_cancelled"])
@pytest.mark.parametrize("case", _cases(), ids=lambda c: f"{c['symbol']}_{c['side']}")
def test_real_stop_fill_is_not_naked(harness, tmp_path, case, variant):
    r = harness.replay_incident(case, variant, tmp_path)
    assert r["ok"], (r["fails"], r["trace"])
    assert r["sent"] == 0


def test_order_ids_above_2_pow_53_are_exact():
    big = "8389766297027474837"
    assert prb.order_id_int(big) == 8389766297027474837
    assert prb.order_id_int(8389766297027474837) == 8389766297027474837
    assert prb.order_key({"orderId": big}) == f"orderId:{big}"
    assert prb.order_id_int("") == 0 and prb.order_id_int(None) == 0 and prb.order_id_int(True) == 0


def test_eth_actual_order_is_queried_by_exact_id(harness):
    case = next(c for c in _cases() if c["symbol"] == "ETHUSDT")
    ex = harness._fixture_exchange(case)
    asked = []
    real = ex.query_order

    async def spy(symbol, order_id=None, client_order_id=""):
        asked.append(order_id)
        return await real(symbol, order_id=order_id, client_order_id=client_order_id)

    ex.query_order = spy
    kind, qty, _ = asyncio.run(psm._order_outcome(ex, "ETHUSDT", f"algoId:{case['algo']['algoId']}"))
    assert asked == [int(case["algo"]["actualOrderId"])]
    assert kind == psm.O_FIRED_FILLED and qty == pytest.approx(0.047)
