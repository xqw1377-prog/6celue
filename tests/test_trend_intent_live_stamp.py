from types import SimpleNamespace

from engine.live.exec_safety import intent_binding_blocks
from engine.live.exec_submit import bound_open_client_order_id
from engine.live.order_intent import snapshot_trade_event


def test_authorized_trend_intent_is_stamped_live_executable(monkeypatch):
    monkeypatch.setenv("V5_TREND_SHADOW", "0")
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "1")
    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "1")
    evt = SimpleNamespace(
        engine_source="TREND",
        side="LONG",
        event="OPEN_LONG",
        entry_price=100.0,
        stop_loss=99.0,
    )

    snap = snapshot_trade_event(evt, evt_side="LONG")

    assert snap["live_executable"] is True
    assert snap.get("shadow") is not True


def test_disabled_trend_intent_is_durably_shadow_stamped(monkeypatch):
    monkeypatch.setenv("V5_TREND_SHADOW", "1")
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "1")
    evt = SimpleNamespace(engine_source="TREND", side="LONG", event="OPEN_LONG")

    snap = snapshot_trade_event(evt, evt_side="LONG")

    assert snap["live_executable"] is False
    assert snap["shadow"] is True
    assert snap["shadow_mode"] == "TREND"


def test_fast_probe_trend_intent_uses_final_gate_coid_contract():
    signal_id = (
        "BCHUSDT|TREND|FAST_PROBE|BCHUSDT|LONG|"
        "1789747740000|LONG|major-trend-fast-v1"
    )
    intent = SimpleNamespace(
        signal_id=signal_id,
        client_order_id=bound_open_client_order_id(signal_id, "TREND"),
        origin_engine="TREND",
    )

    assert intent.client_order_id.startswith("TRD")
    assert intent_binding_blocks(intent) == (False, "")
