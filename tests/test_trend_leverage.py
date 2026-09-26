"""Exchange leverage 20x floor vs risk-first notional. Account lev is not 20x."""
from __future__ import annotations

from engine.trend.capital import apply_leg_sizing, build_legs
from engine.trend.engine import TrendEngine
from engine.trend.leverage import (
    REJECT_LIQ,
    account_effective_leverage,
    level_exchange_leverage,
    notional_from_risk,
    required_margin,
    size_symbol,
)
from engine.trend.mandate import TrendMandate
from engine.trend.ranker import rank_universe, select_basket
from engine.orthogonal.decision_engine import DE_TREND_HIGH, DE_TREND_LOW
from engine.orthogonal.rolling_book import SymbolWindow


def _uncap(monkeypatch) -> None:
    monkeypatch.setenv("V5_P0_TREND_LEV_CAP", "0")


def _mandate(**kw) -> TrendMandate:
    d = dict(
        trend_event_id="trend_lev",
        direction="LONG",
        trend_level="LOW",
        risk_budget_multiplier=0.30,
        leverage_cap_multiplier=0.40,
        max_symbols=2,
        close_barrier="PASSED",
        requested_exchange_leverage=20,
        capital_multiplier=0.30,
        entry_stage_multiplier=1.0,
        minimum_exchange_leverage=20,
        required_liquidation_buffer_ratio=2.0,
        decision_state=DE_TREND_LOW,
        evidence_snapshot={"btc_return_180s": 0.024, "resonance_ok": True, "volume_ok": True},
    )
    d.update(kw)
    return TrendMandate(**d)


def _win(sym: str, ret: float, vol: float = 1e6) -> SymbolWindow:
    px = 100.0
    return SymbolWindow(
        symbol=sym,
        ready=True,
        ret=ret,
        vol_180=vol,
        price_now=px,
        price_then=px / (1.0 + ret),
        age_s=180.0,
    )


def test_notional_is_loss_over_stop_not_times_leverage():
    n = notional_from_risk(allowed_loss=50.0, stop_distance=0.01)
    assert abs(n - 5000.0) < 1e-9
    assert abs(required_margin(notional=n, exchange_leverage=20) - 250.0) < 1e-9


def test_low_medium_high_exchange_leverage():
    assert level_exchange_leverage("LOW") == 20
    assert level_exchange_leverage("MEDIUM") == 30
    assert level_exchange_leverage("HIGH") == 50


def test_size_records_three_leverages(monkeypatch):
    _uncap(monkeypatch)
    monkeypatch.setenv("TREND_ALLOW_MARGIN_WIDEN", "1")
    sz = size_symbol(
        symbol="BTCUSDT",
        role="ANCHOR",
        allowed_loss=50.0,
        stop_distance=0.01,
        level="LOW",
        equity=10_000.0,
    )
    assert sz.liquidation_buffer_passed
    assert sz.requested_exchange_leverage == 20
    assert sz.actual_exchange_leverage == 20
    assert abs(sz.position_notional - 5000.0) < 1e-6
    assert sz.position_leverage > 0
    assert sz.account_effective_leverage_after < 20
    assert abs(sz.account_effective_leverage_after - account_effective_leverage(total_notional=5000.0, equity=10_000.0)) < 1e-9


def test_buffer_fail_rejects_symbol_does_not_drop_below_20x(monkeypatch):
    _uncap(monkeypatch)
    monkeypatch.setenv("TREND_ALLOW_MARGIN_WIDEN", "0")
    sz = size_symbol(
        symbol="ALTTHINUSDT",
        role="LEADER",
        allowed_loss=50.0,
        stop_distance=0.04,
        level="LOW",
        equity=10_000.0,
    )
    assert sz.liquidation_buffer_passed is False
    assert sz.reject_reason == REJECT_LIQ
    assert sz.actual_exchange_leverage == 20
    assert sz.requested_exchange_leverage == 20
    assert sz.position_notional == 0.0


def test_high_50x_widens_margin_instead_of_cutting_leverage(monkeypatch):
    _uncap(monkeypatch)
    monkeypatch.setenv("TREND_ALLOW_MARGIN_WIDEN", "1")
    sz = size_symbol(
        symbol="BTCUSDT",
        role="ANCHOR",
        allowed_loss=50.0,
        stop_distance=0.012,
        level="HIGH",
        equity=10_000.0,
    )
    assert sz.liquidation_buffer_passed
    assert sz.actual_exchange_leverage == 50
    assert sz.requested_exchange_leverage == 50
    assert sz.required_margin > sz.position_notional / 50.0 + 1e-9
    assert sz.position_leverage <= 50.0 + 1e-9


def test_plan_legs_carry_leverage_fields(monkeypatch):
    _uncap(monkeypatch)
    m = _mandate()
    windows = {
        "BTCUSDT": _win("BTCUSDT", 0.024, 8e6),
        "ETHUSDT": _win("ETHUSDT", 0.020, 5e6),
    }
    eng = TrendEngine()
    plan = eng.plan_entry(m, windows, equity=10_000.0, available_balance=10_000.0)
    assert plan.ok
    for lg in plan.legs:
        assert lg.requested_exchange_leverage == 20
        assert lg.actual_exchange_leverage == 20
        assert lg.liquidation_buffer_passed
        assert lg.position_notional > 0
        assert lg.worst_case_loss > 0
        assert lg.account_effective_leverage_after < 8.0
    assert plan.equity_used == 10_000.0


def test_cluster_worst_case_stays_inside_level_budget():
    m = _mandate(
        trend_level="HIGH",
        risk_budget_multiplier=1.0,
        leverage_cap_multiplier=1.0,
        max_symbols=4,
        requested_exchange_leverage=50,
        capital_multiplier=1.0,
        entry_stage_multiplier=0.50,
        decision_state=DE_TREND_HIGH,
    )
    windows = {
        "BTCUSDT": _win("BTCUSDT", 0.030, 8e6),
        "ETHUSDT": _win("ETHUSDT", 0.025, 5e6),
        "BNBUSDT": _win("BNBUSDT", 0.022, 3e6),
        "SOLUSDT": _win("SOLUSDT", 0.021, 4e6),
    }
    ranked = rank_universe(windows, m)
    basket = select_basket(ranked, m)
    legs = build_legs(basket, m)
    kept, _rej, why = apply_leg_sizing(legs, m, equity=10_000.0)
    assert why == "OK"
    assert kept
    worst = sum(lg.worst_case_loss for lg in kept)
    assert worst <= 10_000.0 * 0.01 * 1.0 + 1e-6


def test_thin_leader_not_auto_selected_for_20x():
    m = _mandate()
    windows = {
        "BTCUSDT": _win("BTCUSDT", 0.024, 8e6),
        "ETHUSDT": _win("ETHUSDT", 0.020, 5e6),
        "THINUSDT": _win("THINUSDT", 0.030, 1e5),
    }
    ranked = rank_universe(windows, m)
    assert not any(c.symbol == "THINUSDT" for c in ranked)
    basket = select_basket(ranked, m)
    assert all(c.symbol != "THINUSDT" for c in basket)


def test_missing_equity_is_fail_closed():
    from engine.trend.ranker import RankedCoin

    m = _mandate()
    basket = [RankedCoin(symbol="BTCUSDT", role="ANCHOR", score=1.0, ret_180s=0.02, vol_180=8e6)]
    legs = build_legs(basket, m)
    kept, rej, why = apply_leg_sizing(legs, m, equity=None)
    assert why == "EQUITY_UNKNOWN"
    assert not kept
    assert rej


def test_p0_cap_sizes_margin_at_5x_not_20x(monkeypatch):
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setenv("V5_P0_TREND_LEV_CAP", "5")
    monkeypatch.setenv("V5_OPEN_MIN_LEVERAGE", "0")
    monkeypatch.setenv("TREND_ALLOW_MARGIN_WIDEN", "0")
    from engine.trend.leverage import executable_exchange_leverage, size_symbol

    assert executable_exchange_leverage("LOW") == 5
    sz = size_symbol(
        symbol="BTCUSDT",
        role="ANCHOR",
        allowed_loss=50.0,
        stop_distance=0.01,
        level="LOW",
        equity=10_000.0,
    )
    assert sz.requested_exchange_leverage == 20
    assert sz.actual_exchange_leverage == 5
    assert abs(sz.position_notional - 5000.0) < 1e-6
    assert abs(sz.required_margin - 1000.0) < 1e-6


def test_available_short_scales_or_rejects(monkeypatch):
    _uncap(monkeypatch)
    monkeypatch.setenv("TREND_ALLOW_MARGIN_WIDEN", "0")
    from engine.trend.capital import apply_leg_sizing, build_legs
    from engine.trend.ranker import RankedCoin

    m = _mandate(trend_level="LOW", risk_budget_multiplier=1.0)
    basket = [RankedCoin("ETHUSDT", "CORE", 1.0, 0.02, 1e6)]
    legs = build_legs(basket, m, stage="FAST_ENTRY", invalidation_pct=0.012)
    kept, rejected, why = apply_leg_sizing(legs, m, equity=10_000.0, available_balance=1.0)
    assert kept == []
    assert any(x.reject_reason == "AVAILABLE_SHORT" for x in rejected) or why == "AVAILABLE_SHORT"


def test_revalidate_rejects_stale_equity_and_higher_live_lev():
    from engine.trend.leverage import revalidate_at_execute

    ok, why = revalidate_at_execute(
        plan_equity=10_000.0,
        live_equity=7_000.0,
        required_margin=200.0,
        available_balance=7_000.0,
        plan_leverage=5,
        live_leverage=5,
    )
    assert ok is False
    assert why == "EQUITY_STALE"
    ok2, why2 = revalidate_at_execute(
        plan_equity=10_000.0,
        live_equity=10_000.0,
        required_margin=200.0,
        available_balance=10_000.0,
        plan_leverage=5,
        live_leverage=20,
    )
    assert ok2 is False
    assert "LEVERAGE_MISMATCH" in why2
    ok3, _ = revalidate_at_execute(
        plan_equity=10_000.0,
        live_equity=10_000.0,
        required_margin=200.0,
        available_balance=10_000.0,
        plan_leverage=5,
        live_leverage=4,
    )
    assert ok3 is True
