"""MR same-direction cluster budget, window, and float-loss add block."""

from types import SimpleNamespace

from engine.live import mr_cluster as cluster
from engine.live import protection_slots as slots


def setup_function() -> None:
    cluster.reset_for_tests()
    slots.reset_for_tests()


def _sw(agents: dict) -> SimpleNamespace:
    return SimpleNamespace(_live_agents=agents)


def _mr_agent(symbol: str, side: str, *, upnl: float, stop_risk_fields=None):
    entry, stop, qty = stop_risk_fields or (100.0, 99.0, 10.0)  # 10 U stop
    pos = SimpleNamespace(
        side=side,
        confirmed=True,
        position_qty=qty,
        entry_price=entry,
        stop_loss=stop,
        unrealized_pnl=upnl,
    )
    return SimpleNamespace(
        symbol=symbol,
        trader=SimpleNamespace(_position=pos, _pending_engine="MR"),
        state=SimpleNamespace(
            position_open=True,
            position_side=side,
            entry_price=entry,
            stop_loss=stop,
            unrealized_pnl=upnl,
            engine_source="MR",
        ),
    )


def test_trend_skips_cluster():
    ok, reason = cluster.evaluate_mr_cluster(
        symbol="ETHUSDT",
        side="SHORT",
        engine="TREND",
        new_stop_risk=40.0,
        state_writer=_sw({}),
        wallet=5000.0,
    )
    assert ok is True
    assert reason == "OK"


def test_cluster_stop_budget_blocks_third_correlated_short(monkeypatch):
    monkeypatch.setenv("V5_LIVE_RISK_PCT", "0.01")
    monkeypatch.setenv("V5_MR_CLUSTER_STOP_UNITS", "2")
    # unit = 50; max cluster = 100. Two 40U members + 40U new > 100
    agents = {
        "XMRUSDT": _mr_agent("XMRUSDT", "SELL", upnl=-2.0, stop_risk_fields=(100.0, 96.0, 10.0)),
        "ORDIUSDT": _mr_agent("ORDIUSDT", "SELL", upnl=-3.0, stop_risk_fields=(100.0, 96.0, 10.0)),
    }
    ok, reason = cluster.evaluate_mr_cluster(
        symbol="TAOUSDT",
        side="SHORT",
        engine="MR",
        new_stop_risk=40.0,
        state_writer=_sw(agents),
        wallet=5000.0,
    )
    assert ok is False
    assert reason.startswith("MrClusterStopBudget")


def test_window_new_risk_blocks_burst(monkeypatch):
    monkeypatch.setenv("V5_LIVE_RISK_PCT", "0.01")
    monkeypatch.setenv("V5_CAPITAL_ACTIVE_PCT", "0.5")
    monkeypatch.setenv("V5_MR_WINDOW_S", "720")
    monkeypatch.setenv("V5_MR_WINDOW_NEW_UNITS", "1")
    wallet = 315.0
    entry, stop, lev = 100.0, 92.5, 8
    slot_risk = cluster.planned_stop_risk_usd(
        entry=entry,
        stop=stop,
        qty=0.0,
        wallet=wallet,
        leverage=lev,
        cap_to_unit=True,
    )
    cluster.record_mr_open("FETUSDT", "SHORT", slot_risk, now=1000.0)
    ok, reason = cluster.evaluate_mr_cluster(
        symbol="ETHUSDT",
        side="SHORT",
        engine="MR",
        new_stop_risk=slot_risk,
        state_writer=_sw({}),
        wallet=wallet,
        now=1060.0,
        entry=entry,
        stop=stop,
        leverage=lev,
    )
    assert ok is False
    assert reason.startswith("MrWindowNewRisk")


def test_slot_planned_risk_passes_window_without_entry_prices(monkeypatch):
    monkeypatch.setenv("V5_LIVE_RISK_PCT", "0.01")
    monkeypatch.setenv("V5_CAPITAL_ACTIVE_PCT", "0.5")
    wallet = 333.0
    entry, stop, lev = 100.0, 92.5, 18
    planned = cluster.planned_stop_risk_usd(
        entry=entry,
        stop=stop,
        qty=0.0,
        wallet=wallet,
        leverage=lev,
        cap_to_unit=True,
    )
    ok, reason = cluster.evaluate_mr_cluster(
        symbol="ETHUSDT",
        side="LONG",
        engine="MR",
        new_stop_risk=planned,
        state_writer=_sw({}),
        wallet=wallet,
    )
    assert ok is True
    assert reason == "OK"


def test_slot_sized_mr_passes_window_cap(monkeypatch):
    monkeypatch.setenv("V5_LIVE_RISK_PCT", "0.0326")
    monkeypatch.setenv("V5_CAPITAL_ACTIVE_PCT", "0.5")
    monkeypatch.setenv("V5_MR_WINDOW_NEW_UNITS", "1")
    wallet = 333.0
    entry, stop, lev = 2640.0, 2580.0, 18
    planned = cluster.planned_stop_risk_usd(
        entry=entry,
        stop=stop,
        qty=0.0,
        wallet=wallet,
        leverage=lev,
        cap_to_unit=True,
    )
    assert planned > cluster.unit_risk_usd(wallet)
    ok, reason = cluster.evaluate_mr_cluster(
        symbol="ETHUSDT",
        side="LONG",
        engine="MR",
        new_stop_risk=planned,
        state_writer=_sw({}),
        wallet=wallet,
        entry=entry,
        stop=stop,
        leverage=lev,
    )
    assert ok is True
    assert reason == "OK"


def test_float_loss_blocks_add_after_cluster_red(monkeypatch):
    monkeypatch.setenv("V5_LIVE_RISK_PCT", "0.01")
    monkeypatch.setenv("V5_MR_CLUSTER_STOP_UNITS", "4")
    monkeypatch.setenv("V5_MR_ADD_BLOCK_UNITS", "1")
    # unit=50; block if cluster upnl <= -50
    agents = {
        "XMRUSDT": _mr_agent("XMRUSDT", "SELL", upnl=-30.0, stop_risk_fields=(100.0, 99.0, 10.0)),
        "ORDIUSDT": _mr_agent("ORDIUSDT", "SELL", upnl=-25.0, stop_risk_fields=(100.0, 99.0, 10.0)),
    }
    ok, reason = cluster.evaluate_mr_cluster(
        symbol="LTCUSDT",
        side="SHORT",
        engine="MR",
        new_stop_risk=10.0,
        state_writer=_sw(agents),
        wallet=5000.0,
    )
    assert ok is False
    assert reason.startswith("MrClusterFloatLoss")


def test_first_mr_short_allowed(monkeypatch):
    monkeypatch.setenv("V5_LIVE_RISK_PCT", "0.01")
    ok, reason = cluster.evaluate_mr_cluster(
        symbol="ETHUSDT",
        side="SHORT",
        engine="MR",
        new_stop_risk=40.0,
        state_writer=_sw({}),
        wallet=5000.0,
    )
    assert ok is True
    assert reason == "OK"


def test_pre_sizing_risk_and_final_notional_share_slot_budget(monkeypatch):
    from engine.capital_opportunity import OpportunityDecision

    monkeypatch.setenv("V5_LIVE_RISK_PCT", "0.01")
    monkeypatch.setenv("V5_CAPITAL_ACTIVE_PCT", "0.5")
    wallet = 315.0
    decision = OpportunityDecision(
        score=20.0,
        band="DEFENSE",
        target_leverage=8,
        margin_pct_wallet=0.5 / 7.0,
        reserve_pct=0.5,
        active_pct=0.5,
        max_positions=7,
    )
    planned = cluster.planned_stop_risk_usd(
        entry=100.0,
        stop=92.5,
        qty=0.0,
        wallet=wallet,
        leverage=8,
        cap_to_unit=True,
        decision=decision,
    )
    capped_notional = cluster.cap_notional_to_mr_risk(
        360.0,
        entry=100.0,
        stop=92.5,
        wallet=wallet,
        leverage=8,
        decision=decision,
    )
    slot_margin = wallet * 0.5 / 7.0
    slot_notional = slot_margin * 8.0
    expected_risk = abs(100.0 - 92.5) * (slot_notional / 100.0)

    assert abs(planned - expected_risk) < 1e-6
    assert abs(capped_notional - slot_notional) < 1e-6


def test_aligned_mr_multiplier_reduces_slot_notional(monkeypatch):
    from engine.capital_opportunity import OpportunityDecision

    monkeypatch.setenv("V5_LIVE_RISK_PCT", "0.01")
    monkeypatch.setenv("V5_CAPITAL_ACTIVE_PCT", "0.5")
    decision = OpportunityDecision(
        score=20.0,
        band="DEFENSE",
        target_leverage=8,
        margin_pct_wallet=0.5 / 7.0,
        reserve_pct=0.5,
        active_pct=0.5,
        max_positions=7,
    )
    full = cluster.cap_notional_to_mr_risk(
        360.0,
        entry=100.0,
        stop=92.5,
        wallet=315.0,
        leverage=8,
        decision=decision,
        risk_mult=1.0,
    )
    half_risk = cluster.planned_stop_risk_usd(
        entry=100.0,
        stop=92.5,
        qty=0.0,
        wallet=315.0,
        leverage=8,
        cap_to_unit=True,
        decision=decision,
        risk_mult=0.5,
    )
    full_risk = cluster.planned_stop_risk_usd(
        entry=100.0,
        stop=92.5,
        qty=0.0,
        wallet=315.0,
        leverage=8,
        cap_to_unit=True,
        decision=decision,
        risk_mult=1.0,
    )
    assert half_risk < full_risk
    assert abs(half_risk * 2.0 - full_risk) < 1e-6
