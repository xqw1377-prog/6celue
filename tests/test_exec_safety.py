"""P0 execution-safety: shadow stamp, close-None, worker resume."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

from engine.live.exec_safety import close_result_is_filled, shadow_blocks_intent
from engine.live.order_intent import TERMINAL, get_store, reset_store
from engine.live.order_worker import OrderWorker
from engine.trend.capital import TrendLeg, STAGE_FAST
from engine.trend.intent_keys import trend_client_order_id
from engine.trend.live_runner import persist_trend_open_intent
from engine.trend.mandate import TrendMandate
from engine.orthogonal.decision_engine import DE_TREND_HIGH
from engine.trend.engine import reset_trend_engine_for_tests


def _mandate() -> TrendMandate:
    return TrendMandate(
        trend_event_id="trend_shadow_t",
        direction="LONG",
        trend_level="HIGH",
        risk_budget_multiplier=1.0,
        leverage_cap_multiplier=1.0,
        max_symbols=4,
        close_barrier="PASSED",
        decision_state=DE_TREND_HIGH,
        decision_id="pd_rev_shadow",
        evidence_snapshot={"btc_return_180s": 0.024, "resonance_ok": True, "volume_ok": True},
    )


def test_close_none_is_not_filled():
    assert close_result_is_filled(None) is False
    assert close_result_is_filled(SimpleNamespace(error="timeout", executed_qty=0, status="", order_id=0)) is False
    assert close_result_is_filled(SimpleNamespace(error="", executed_qty=0, status="NEW", order_id=0)) is False
    assert close_result_is_filled(SimpleNamespace(error="", executed_qty=1.2, status="FILLED", order_id=9)) is True
    assert close_result_is_filled(SimpleNamespace(error="", executed_qty=0.1, status="PARTIALLY_FILLED", order_id=9)) is False


def test_shadow_stamped_blocks_after_env_off(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("V5_TREND_SHADOW", "1")
    reset_store()
    reset_trend_engine_for_tests()
    store = get_store(tmp_path)
    m = _mandate()
    leg = TrendLeg(
        "ETHUSDT", "CORE", "LONG", STAGE_FAST, 0.30, 0.15, 0.012, 1.0,
        position_notional=500.0, worst_case_loss=6.0,
    )
    key = persist_trend_open_intent(mandate=m, leg=leg, state_dir=tmp_path, price=100.0, enqueue=False)
    it = store.get_by_coid(trend_client_order_id(key, symbol="ETHUSDT", direction="LONG", stage="FAST_ENTRY")) or next(
        x for x in store.all() if x.origin_engine == "TREND"
    )
    assert it.status == "SHADOW"
    assert it.status in TERMINAL
    assert it.evt_snapshot.get("shadow") is True
    assert it.evt_snapshot.get("live_executable") is False
    assert it.quantity > 0
    monkeypatch.setenv("V5_TREND_SHADOW", "0")
    assert shadow_blocks_intent(it) is True
    recycled = store.recycle_unsubmitted(it.intent_id)
    assert recycled is None
    assert store.get(it.intent_id).status == "SHADOW"


def test_historical_trend_pending_without_live_stamp_blocked(monkeypatch):
    monkeypatch.setenv("V5_TREND_SHADOW", "0")
    it = SimpleNamespace(
        origin_engine="TREND",
        status="PENDING",
        evt_snapshot={"intent_kind": "TREND_OPEN"},
        submit_attempted=lambda: False,
    )
    assert shadow_blocks_intent(it) is True
    it.evt_snapshot = {"intent_kind": "TREND_OPEN", "live_executable": True, "shadow": False}
    assert shadow_blocks_intent(it) is False


def test_worker_close_none_stays_unknown(tmp_path: Path):
    reset_store()
    store = get_store(tmp_path)
    it = store.create(
        signal_id="ETHUSDT|TREND_EXIT|1",
        client_order_id="V5Ceth1",
        symbol="ETHUSDT",
        side="LONG",
        origin_engine="TREND",
        entry_mode="TREND_EXIT",
        evt_snapshot={"intent_kind": "TREND_EXIT", "reduce_only": True},
        emit_event=False,
    )

    class _Cli:
        async def close_position(self, symbol, client_order_id="", **_kw):
            return None

    flattened = {"n": 0}

    class _Trader:
        def force_flatten(self):
            flattened["n"] += 1

        def confirm_flatten_complete(self):
            pass

    agent = SimpleNamespace(client=_Cli(), trader=_Trader(), symbol="ETHUSDT")
    worker = OrderWorker(store, agents={"ETHUSDT": agent}, client=_Cli())
    out = asyncio.run(worker.execute_close(it, agent))
    assert out is not None
    assert out.status == "UNKNOWN"
    assert flattened["n"] == 0


def test_worker_resume_does_not_execute_shadow(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("V5_TREND_SHADOW", "0")
    reset_store()
    store = get_store(tmp_path)
    it = store.create(
        signal_id="ETHUSDT|TREND|hist|FAST|LONG",
        client_order_id="TRDhist1",
        symbol="ETHUSDT",
        side="LONG",
        origin_engine="TREND",
        entry_mode="FAST_ENTRY",
        evt_snapshot={"intent_kind": "TREND_OPEN", "shadow": True, "shadow_mode": "TREND"},
        emit_event=False,
    )
    worker = OrderWorker(store, agents={})
    asyncio.run(worker.resume_from_disk())
    latest = store.get(it.intent_id)
    assert latest is not None
    assert latest.status == "SHADOW"

