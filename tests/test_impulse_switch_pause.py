"""Narrow pause for impulse-switch aligned opens. Default stays off."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from engine.live.confirm_queue import load_items, restore_into_trader, upsert_item
from engine.trader import Side, V4LiveTrader
from engine.live.impulse_switch_pause import (
    active_switch_id,
    candidate_action,
    matching_switch_side,
    note_guard_snapshot,
    pause_enabled,
    record_pause,
    reset_for_tests,
    should_pause,
)
from engine.live.order_intent import OrderIntentStore
from engine.live.order_worker import OrderWorker
from engine.live.portfolio_risk_budget import release_reserved_unsent
class Snap:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class Trader:
    def __init__(self):
        self._pending_signal_bar = -1
        self._position = None
        self._bar_idx = 4


def _snap(state, reason, ml, ms, blocked):
    return Snap(
        guard_state=state,
        block_reason=reason,
        mr_long_permission=ml,
        mr_short_permission=ms,
        blocked_side=blocked,
    )


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    reset_for_tests()
    monkeypatch.delenv("V5_P0_IMPULSE_SWITCH_PAUSE", raising=False)
    yield
    reset_for_tests()
    monkeypatch.delenv("V5_P0_IMPULSE_SWITCH_PAUSE", raising=False)


def _open_long_switch():
    note_guard_snapshot(
        _snap("OFF", "MR_PREMISE_WEAK", "DENY", "ALLOW", "LONG"),
        _snap("OFF", "IMPULSE_4H_REVERSAL(stalled=DOWN)", "ALLOW", "DENY", "SHORT"),
    )


def test_default_off_even_after_a_real_switch():
    _open_long_switch()
    assert pause_enabled() is False
    assert matching_switch_side("P0_ALIGNED_MR", "LONG") == "LONG"
    assert should_pause("P0_ALIGNED_MR", "LONG", "LONG") is False


def test_switch_must_be_observed():
    note_guard_snapshot(
        None,
        _snap("OFF", "IMPULSE_4H_REVERSAL(stalled=DOWN)", "ALLOW", "DENY", "SHORT"),
    )
    assert matching_switch_side("P0_ALIGNED_MR", "LONG") == ""
    note_guard_snapshot(
        _snap("OFF", "IMPULSE_4H_REVERSAL(stalled=DOWN)", "ALLOW", "DENY", "SHORT"),
        _snap("OFF", "IMPULSE_4H_REVERSAL(stalled=DOWN)", "ALLOW", "DENY", "SHORT"),
    )
    assert matching_switch_side("P0_ALIGNED_MR", "LONG") == ""


def test_pause_is_only_the_aligned_side_that_switched(monkeypatch):
    monkeypatch.setenv("V5_P0_IMPULSE_SWITCH_PAUSE", "1")
    _open_long_switch()
    assert should_pause("P0_ALIGNED_MR", "LONG", "LONG") is True
    assert should_pause("P0_ALIGNED_MR", "SHORT", "") is False
    assert should_pause("MR_EDGE", "LONG", "") is False
    assert should_pause("MR_EDGE", "LONG", "LONG") is False
    assert matching_switch_side("MR_EDGE", "LONG") == ""


def test_window_closes_when_the_allowed_side_changes(monkeypatch):
    monkeypatch.setenv("V5_P0_IMPULSE_SWITCH_PAUSE", "1")
    _open_long_switch()
    note_guard_snapshot(
        _snap("OFF", "IMPULSE_4H_REVERSAL(stalled=DOWN)", "ALLOW", "DENY", "SHORT"),
        _snap("DIRECTIONAL_UP", "MR_PREMISE_BROKEN", "ALLOW", "DENY", "SHORT"),
    )
    assert matching_switch_side("P0_ALIGNED_MR", "LONG") == ""
    assert should_pause("P0_ALIGNED_MR", "LONG", "") is False
    # A candidate already stamped inside the window stays in scope.
    assert should_pause("P0_ALIGNED_MR", "LONG", "LONG") is True


def _item(signal_id, source, switch_side, mode="MR_EDGE"):
    return {
        "signal_id": signal_id,
        "symbol": "ETHUSDT",
        "side": "LONG",
        "origin_engine": "MR",
        "entry_mode": mode,
        "entry_source": source,
        "impulse_switch_side": switch_side,
        "created_at": time.time(),
        "created_bar_ts": 1,
        "required_confirm_bars": 4,
        "confirmed_bars": 1,
        "expires_at": 9_000_000_000.0,
        "portfolio_snapshot_version": "",
        "status": "WAITING",
    }


def test_restore_drops_the_target_and_keeps_the_edge(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_P0_IMPULSE_SWITCH_PAUSE", "1")
    _open_long_switch()
    upsert_item(_item("ETH|MR|1|LONG|mr-4h-edge-v5", "P0_ALIGNED_MR", "LONG"), tmp_path)
    upsert_item(_item("ETH|MR|1|LONG|edge-other", "MR_EDGE", ""), tmp_path)
    # The second id is a different candidate. Restore picks the first symbol match.
    # Put the target first, then call restore: it must drop the target and not install it.
    trader = Trader()
    got = restore_into_trader(trader, symbol="ETHUSDT", state_dir=tmp_path)
    assert got is None
    assert trader._pending_signal_bar < 0
    left = load_items(tmp_path)
    assert [it["signal_id"] for it in left] == ["ETH|MR|1|LONG|edge-other"]
    lines = (tmp_path / "impulse_switch_pause_shadow.jsonl").read_text(encoding="utf8").splitlines()
    row = json.loads(lines[0])
    assert row["reject_reason"] == "IMPULSE_SWITCH_PAUSE"
    assert row["entry_source"] == "P0_ALIGNED_MR"
    assert row["path"] == "restore"
    got_edge = restore_into_trader(Trader(), symbol="ETHUSDT", state_dir=tmp_path)
    assert got_edge is not None
    assert got_edge["entry_mode"] == "MR_EDGE"


def test_restore_while_off_keeps_entry_mode(tmp_path):
    _open_long_switch()
    upsert_item(_item("ETH|MR|2|LONG|mr-4h-edge-v5", "P0_ALIGNED_MR", "LONG"), tmp_path)
    trader = Trader()
    got = restore_into_trader(trader, symbol="ETHUSDT", state_dir=tmp_path)
    assert got is not None
    assert trader._pending_entry_mode == "MR_EDGE"
    assert trader._pending_entry_source == "P0_ALIGNED_MR"
    assert trader._pending_impulse_switch_side == "LONG"


def test_position_exit_code_does_not_call_the_pause():
    src = Path("engine/trader.py").read_text(encoding="utf8")
    start = src.index("    def _manage_position")
    end = src.index("\n    def ", start + 10)
    assert "impulse_switch_pause" not in src[start:end]


def test_direct_arm_does_not_create_a_pending(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_P0_IMPULSE_SWITCH_PAUSE", "1")
    _open_long_switch()

    class Arm:
        coin = "ETH"
        _cur_ts_ms = 1_700_000_000_000
        _p0_aligned_mr = True
        _signal_entry_mode = "MR_EDGE"
        _pending_signal_bar = -1
        risk_pct = 0.05
        _state_dir = tmp_path

        def _make_pending_signal_id(self, signal):
            return V4LiveTrader._make_pending_signal_id(self, signal)

    arm = Arm()
    V4LiveTrader._arm_pending(arm, Side.LONG)
    assert arm._pending_signal_bar < 0
    assert not hasattr(arm, "_pending_entry_mode")
    rows = (tmp_path / "impulse_switch_pause_shadow.jsonl").read_text(encoding="utf8").splitlines()
    assert json.loads(rows[0])["path"] == "arm"
    assert list(tmp_path.glob("confirm_queue.json")) == []


def test_later_snapshots_keep_one_switch_id(monkeypatch):
    monkeypatch.setenv("V5_P0_IMPULSE_SWITCH_PAUSE", "1")
    _open_long_switch()
    first = active_switch_id()
    same = _snap("OFF", "IMPULSE_4H_REVERSAL(stalled=DOWN)", "ALLOW", "DENY", "SHORT")
    note_guard_snapshot(same, same)
    note_guard_snapshot(same, same)
    assert active_switch_id() == first
    assert first
    assert matching_switch_side("P0_ALIGNED_MR", "LONG") == "LONG"
    assert candidate_action("P0_ALIGNED_MR", "LONG", "LONG") == "pause"
    assert matching_switch_side("MR_EDGE", "LONG") == ""
    assert candidate_action("MR_EDGE", "LONG", "") == ""
    note_guard_snapshot(
        same,
        _snap("DIRECTIONAL_DOWN", "MR_PREMISE_WEAK", "DENY", "ALLOW", "LONG"),
    )
    assert active_switch_id() == ""
    assert matching_switch_side("P0_ALIGNED_MR", "LONG") == ""


def test_would_pause_is_a_record_not_a_block(tmp_path):
    _open_long_switch()
    side = matching_switch_side("P0_ALIGNED_MR", "LONG")
    assert candidate_action("P0_ALIGNED_MR", "LONG", side) == "would_pause"
    assert should_pause("P0_ALIGNED_MR", "LONG", side) is False
    record_pause(
        signal_id="ETH|MR|3|LONG|mr-4h-edge-v5",
        symbol="ETHUSDT",
        side="LONG",
        entry_source="P0_ALIGNED_MR",
        switch_side=side,
        path="arm",
        planned_risk_pct=0.05,
        state_dir=tmp_path,
        would_pause=True,
    )
    row = json.loads((tmp_path / "impulse_switch_pause_shadow.jsonl").read_text(encoding="utf8"))
    assert row["would_pause"] is True
    assert row["reject_reason"] == ""
    assert row["impulse_switch_id"]


def _quiet_other_gates(monkeypatch):
    monkeypatch.setattr(
        "engine.live.exec_safety.kill_switch_blocks_intent",
        lambda *args, **kwargs: (False, ""),
    )
    monkeypatch.setattr(
        "engine.live.exec_safety.event_mode_blocks_opens",
        lambda *args, **kwargs: (False, ""),
    )
    monkeypatch.setattr(
        "engine.live.exec_safety.final_open_gate_blocks",
        lambda *args, **kwargs: (False, ""),
    )


def test_unsent_pause_clears_reserved_and_keeps_a_sent_hold(tmp_path, monkeypatch):
    _quiet_other_gates(monkeypatch)
    monkeypatch.setenv("V5_P0_IMPULSE_SWITCH_PAUSE", "1")
    _open_long_switch()
    ledger = {
        "reservations": {
            "V5O_ETH_1": {
                "symbol": "ETHUSDT",
                "side": "LONG",
                "status": "RESERVED",
                "risk_usd": 1.0,
            },
            "V5O_ETH_SENT": {
                "symbol": "ETHUSDT",
                "side": "LONG",
                "status": "SUBMITTED",
                "risk_usd": 2.0,
            },
        },
        "trend_opens": [],
        "positions": {},
        "breaches": {},
    }
    (tmp_path / "risk_reservations.json").write_text(json.dumps(ledger), encoding="utf8")
    upsert_item(_item("ETH|MR|4|LONG|mr-4h-edge-v5", "P0_ALIGNED_MR", "LONG"), tmp_path)
    store = OrderIntentStore(tmp_path)
    it = store.create(
        signal_id="ETH|MR|4|LONG|mr-4h-edge-v5",
        client_order_id="V5O_ETH_1",
        symbol="ETHUSDT",
        side="LONG",
        entry_mode="MR_EDGE",
        evt_snapshot={
            "entry_source": "P0_ALIGNED_MR",
            "impulse_switch_side": "LONG",
            "entry_mode": "MR_EDGE",
        },
    )
    calls = []

    class Client:
        def place_market_order(self, *args, **kwargs):
            calls.append(args)
            raise AssertionError("exchange open")

    class Pos:
        confirmed = True

    class Trader:
        def __init__(self):
            self._position = Pos()
            self._pending_signal_bar = 4
            self.force = False

        def abort_open(self, force=False):
            self.force = force
            self._pending_signal_bar = -1

    class State:
        position_open = True

    class Writer:
        _dir = tmp_path

    class Agent:
        symbol = "ETHUSDT"
        trader = Trader()
        state = State()
        state_writer = Writer()
        _risk_key = "V5O_ETH_1"

    worker = OrderWorker(store, agents={"ETHUSDT": Agent()}, client=Client())
    ok, why = worker._should_enqueue(it)
    assert ok is False and why == "IMPULSE_SWITCH_PAUSE"
    out = worker._close_unsent_pause(it, Agent())
    assert out is not None and out.status == "FAILED"
    assert calls == []
    assert Agent.trader.force is True
    assert Agent.trader._position.confirmed is True
    assert Agent.state.position_open is True
    left = json.loads((tmp_path / "risk_reservations.json").read_text(encoding="utf8"))
    assert "V5O_ETH_1" not in left["reservations"]
    assert left["reservations"]["V5O_ETH_SENT"]["status"] == "SUBMITTED"
    assert load_items(tmp_path) == []
    assert release_reserved_unsent(
        tmp_path, symbol="ETHUSDT", side="LONG", keys=["V5O_ETH_SENT"]
    ) == []


def test_unknown_submit_is_not_failed_by_the_pause(tmp_path, monkeypatch):
    _quiet_other_gates(monkeypatch)
    monkeypatch.setenv("V5_P0_IMPULSE_SWITCH_PAUSE", "1")
    _open_long_switch()
    store = OrderIntentStore(tmp_path)
    it = store.create(
        signal_id="ETH|MR|5|LONG|mr-4h-edge-v5",
        client_order_id="V5O_ETH_SENT",
        symbol="ETHUSDT",
        side="LONG",
        evt_snapshot={"entry_source": "P0_ALIGNED_MR", "impulse_switch_side": "LONG"},
    )
    store.mark_submit_attempt(it.intent_id)
    store.mark_status(it.intent_id, "UNKNOWN", order_state="UNKNOWN")
    fresh = store.get(it.intent_id)
    worker = OrderWorker(store)
    ok, why = worker._should_enqueue(fresh)
    assert why != "IMPULSE_SWITCH_PAUSE"
    assert ok is True
    kept = worker._close_unsent_pause(fresh)
    assert kept is not None and kept.status == "UNKNOWN"


def test_missing_source_is_not_treated_as_the_target(monkeypatch):
    monkeypatch.setenv("V5_P0_IMPULSE_SWITCH_PAUSE", "1")
    _open_long_switch()
    assert candidate_action("", "LONG", "") == ""
    assert should_pause("", "LONG", "") is False


def test_shadow_records_coin_state_slot(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_P0_IMPULSE_SWITCH_PAUSE", "1")
    _open_long_switch()
    record_pause(
        signal_id="ETH|MR|9|LONG|mr-4h-edge-v5",
        symbol="ETHUSDT",
        side="LONG",
        entry_source="P0_ALIGNED_MR",
        switch_side="LONG",
        path="arm",
        planned_risk_pct=0.05,
        state_dir=tmp_path,
    )
    row = json.loads((tmp_path / "impulse_switch_pause_shadow.jsonl").read_text(encoding="utf8"))
    assert row["coin_state"]
    assert row["planned_risk_pct"] == 0.05
    assert "entry_mode" not in row
