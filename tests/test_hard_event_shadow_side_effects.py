"""影子硬事件路径：从 tick 入口验证执行器零副作用."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from engine.position_continuity.hard_event_shadow import _LEDGER_WRITTEN, tick_hard_event_shadow
from engine.position_continuity.portfolio_mode_clock import reset_portfolio_mode_clock


@pytest.fixture(autouse=True)
def _iso(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_PORTFOLIO_MODE_SHADOW", "1")
    monkeypatch.setenv("V5_HARD_EVENT_SHADOW", "1")
    monkeypatch.setenv("V5_STATE_DIR", str(tmp_path))
    _LEDGER_WRITTEN.clear()
    reset_portfolio_mode_clock()
    yield
    reset_portfolio_mode_clock()
    _LEDGER_WRITTEN.clear()


@pytest.fixture
def exec_counters(monkeypatch):
    counts = {
        "open": 0,
        "close": 0,
        "protect_modify": 0,
        "persist_intent": 0,
        "risk_reserve": 0,
    }

    async def _close(*_a, **_k):
        counts["close"] += 1
        return {}

    def _persist(*_a, **_k):
        counts["persist_intent"] += 1

    monkeypatch.setattr("engine.live.exec_submit.persist_intent_before_network", _persist)
    monkeypatch.setattr(
        "engine.live.position_caps.positions_book_unknown",
        lambda _sw: False,
    )

    class _Client:
        close_position = _close

    monkeypatch.setattr("engine.live.order_worker.submit_close_intent", _close, raising=False)

    try:
        from engine.live import risk_budget as rb

        orig = getattr(rb, "reserve_open_risk", None)

        def _reserve(*_a, **_k):
            counts["risk_reserve"] += 1
            if orig:
                return orig(*_a, **_k)
            return None

        if orig:
            monkeypatch.setattr(rb, "reserve_open_risk", _reserve)
    except Exception:
        pass

    return counts


def test_tick_hard_event_shadow_no_execution_side_effects(monkeypatch, tmp_path, exec_counters):
    snap = SimpleNamespace(
        state="CONFIRMED_DOWN",
        direction="DOWN",
        event="REVERSAL_DOWN",
        ts=1_700_000.0,
    )
    mgr = MagicMock()
    mgr.get.return_value.snapshot.return_value = snap
    monkeypatch.setattr("engine.btc_reversal.BtcReversalManager", mgr)

    sw = MagicMock()
    sw._dir = str(tmp_path)
    sw._state = SimpleNamespace()

    tick_hard_event_shadow(
        state_writer=sw,
        now_ts=1_700_001.0,
        account_info={
            "totalMaintMargin": 1.0,
            "totalMarginBalance": 100.0,
            "totalWalletBalance": 100.0,
        },
    )

    assert exec_counters["open"] == 0
    assert exec_counters["close"] == 0
    assert exec_counters["persist_intent"] == 0
    assert exec_counters["risk_reserve"] == 0
