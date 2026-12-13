"""Risk-discount fields survive the order snapshot and still size the open."""
from __future__ import annotations

from engine.live.order_intent import reconstruct_trade_event, snapshot_trade_event
from engine.orthogonal.directional_guard import event_is_aligned_mr, open_risk_multiplier
from engine.trader import EventType, Side, TradeEvent


def _event() -> TradeEvent:
    return TradeEvent(
        event=EventType.OPEN_LONG,
        coin="ETH",
        timestamp="t",
        bar_index=1,
        side=Side.LONG,
        entry_price=100.0,
        stop_loss=99.0,
        entry_mode="MR_EDGE",
        entry_source="P0_ALIGNED_MR",
        impulse_switch_side="LONG",
        sizing_source="P0_ALIGNED_MR",
        rs_fill=True,
    )


def test_snapshot_and_rebuild_keep_source_and_fill_mark():
    snap = snapshot_trade_event(_event(), evt_side="LONG")
    assert snap["entry_source"] == "P0_ALIGNED_MR"
    assert snap["impulse_switch_side"] == "LONG"
    assert snap["rs_fill"] is True
    rebuilt = reconstruct_trade_event(snap)
    assert rebuilt.entry_mode == "MR_EDGE"
    assert rebuilt.entry_source == "P0_ALIGNED_MR"
    assert rebuilt.impulse_switch_side == "LONG"
    assert rebuilt.rs_fill is True
    assert rebuilt.sizing_source == "P0_ALIGNED_MR"


def test_relabeled_aligned_open_still_takes_half_risk(monkeypatch):
    monkeypatch.setenv("V5_P0_ALIGNED_MR_SIZE_MULT", "0.5")
    monkeypatch.setenv("V5_RS_FILL_RISK_MULT", "0.5")
    evt = _event()
    evt.entry_mode = "MR_EDGE"
    assert event_is_aligned_mr(evt) is True
    assert open_risk_multiplier(evt) == 0.25
    plain = TradeEvent(
        event=EventType.OPEN_LONG,
        coin="ETH",
        timestamp="t",
        bar_index=1,
        side=Side.LONG,
        entry_mode="MR_EDGE",
    )
    assert event_is_aligned_mr(plain) is False
    assert open_risk_multiplier(plain) == 1.0
