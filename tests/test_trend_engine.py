"""Independent Trend Engine: mandate, rank, budget, add, exit. 4H MR is not called."""
from __future__ import annotations

import inspect

from engine.orthogonal.decision_engine import DE_TREND_HIGH, DE_TREND_LOW, DecisionEngine
from engine.orthogonal.rolling_book import SymbolWindow
from engine.trend.capital import STAGE_FAST, STAGE_FOLLOW, STAGE_PULLBACK, intent_signal_id
from engine.trend.engine import TrendEngine, reset_trend_engine_for_tests
from engine.trend.mandate import TrendMandate, mandate_from_decision, mandate_ready
from engine.trend.policies import can_add
from engine.trend.ranker import rank_universe, select_basket


def _mandate(**kw) -> TrendMandate:
    d = dict(
        trend_event_id="trend_t1",
        direction="LONG",
        trend_level="LOW",
        risk_budget_multiplier=0.30,
        leverage_cap_multiplier=20 / 50,
        max_symbols=2,
        close_barrier="PASSED",
        evidence_snapshot={
            "btc_return_180s": 0.024,
            "aligned_symbols": 19,
            "ready_symbols": 23,
            "market_median_return": 0.011,
            "btc_volume_ratio": 4.1,
            "market_volume_ratio": 3.2,
            "resonance_ok": True,
            "volume_ok": True,
        },
        decision_state=DE_TREND_LOW,
    )
    d.update(kw)
    return TrendMandate(**d)


def _win(sym: str, ret: float, vol: float = 1e6, *, ready: bool = True) -> SymbolWindow:
    px = 100.0
    then = px / (1.0 + ret) if ret > -0.99 else px
    return SymbolWindow(
        symbol=sym,
        ready=ready,
        ret=ret,
        vol_180=vol,
        price_now=px,
        price_then=then,
        age_s=180.0,
    )


def _universe(n_alts: int = 20) -> dict[str, SymbolWindow]:
    out = {
        "BTCUSDT": _win("BTCUSDT", 0.024, 8e6),
        "ETHUSDT": _win("ETHUSDT", 0.020, 5e6),
        "BNBUSDT": _win("BNBUSDT", 0.018, 3e6),
        "SOLUSDT": _win("SOLUSDT", 0.022, 4e6),
    }
    for i in range(n_alts):
        sym = f"ALT{i:02d}USDT"
        out[sym] = _win(sym, 0.016 + i * 0.0003, 1e6 + i * 1e4)
    return out


def test_barrier_required_cannot_open():
    m = _mandate(close_barrier="REQUIRED")
    ok, why = mandate_ready(m)
    assert ok is False
    assert "close_barrier" in why
    eng = TrendEngine()
    plan = eng.plan_entry(m, _universe(), equity=10_000.0, available_balance=10_000.0)
    assert plan.ok is False
    assert not plan.legs


def test_low_uses_low_budget_and_at_most_two_coins():
    m = _mandate()
    eng = TrendEngine()
    plan = eng.plan_entry(m, _universe(), equity=10_000.0, available_balance=10_000.0)
    assert plan.ok
    assert len(plan.legs) <= 2
    assert any(lg.symbol == "BTCUSDT" for lg in plan.legs)
    used = sum(lg.risk_budget_used for lg in plan.legs)
    assert used <= 0.30 + 1e-9
    assert used > 0


def test_direct_high_fast_entry_is_half_not_full():
    m = _mandate(
        trend_level="HIGH",
        risk_budget_multiplier=1.0,
        leverage_cap_multiplier=1.0,
        max_symbols=4,
        decision_state=DE_TREND_HIGH,
    )
    eng = TrendEngine()
    plan = eng.plan_entry(m, _universe(), equity=10_000.0, available_balance=10_000.0)
    assert plan.ok
    assert 3 <= len(plan.legs) <= 4
    used = sum(lg.risk_budget_used for lg in plan.legs)
    assert abs(used - 0.50) < 1e-6
    assert used < 1.0


def test_not_23_coin_average():
    m = _mandate(
        trend_level="HIGH",
        risk_budget_multiplier=1.0,
        leverage_cap_multiplier=1.0,
        max_symbols=4,
        decision_state=DE_TREND_HIGH,
    )
    ranked = rank_universe(_universe(20), m)
    basket = select_basket(ranked, m)
    assert len(basket) <= 4
    assert any(c.symbol == "BTCUSDT" for c in basket)


def test_same_event_symbol_stage_one_intent():
    eng = TrendEngine()
    m = _mandate()
    plan = eng.plan_entry(m, _universe(), equity=10_000.0, available_balance=10_000.0)
    sid = eng.signal_id(plan.legs[0], m.trend_event_id)
    eng.commit_leg(m.trend_event_id, sid)
    assert eng.book.already_intent(m.trend_event_id, sid)
    assert sid == intent_signal_id(plan.legs[0].symbol, m.trend_event_id, STAGE_FAST, "LONG")
    eng.commit_stage(m.trend_event_id, STAGE_FAST, plan.legs)
    again = eng.plan_entry(m, _universe(), equity=10_000.0, available_balance=10_000.0)
    assert again.ok is False
    assert again.skip_reason == "event_already_executed"


def test_no_add_on_unrealized_loss():
    m = _mandate(trend_level="MEDIUM", risk_budget_multiplier=0.60, max_symbols=3, decision_state="TREND_MEDIUM")
    ok, why = can_add(
        mandate=m,
        stage=STAGE_FOLLOW,
        cluster_upnl=-12.0,
        protections_ok=True,
        remaining_budget=0.20,
        resonance_ok=True,
        volume_ok=True,
        btc_giveback=False,
        already_did_stage=False,
        account_unknown=False,
    )
    assert ok is False
    assert why == "no_add_on_loss"


def test_low_never_adds():
    m = _mandate()
    ok, why = can_add(
        mandate=m,
        stage=STAGE_FOLLOW,
        cluster_upnl=10.0,
        protections_ok=True,
        remaining_budget=0.25,
        resonance_ok=True,
        volume_ok=True,
        btc_giveback=False,
        already_did_stage=False,
        account_unknown=False,
    )
    assert ok is False


def test_downgrade_recycles_risk():
    eng = TrendEngine()
    m = _mandate(
        trend_level="MEDIUM",
        risk_budget_multiplier=0.60,
        max_symbols=3,
        decision_state="TREND_MEDIUM",
    )
    plan = eng.plan_manage(
        m,
        open_symbols=["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"],
        scores={"BTCUSDT": 1.0, "ETHUSDT": 0.8, "SOLUSDT": 0.4, "BNBUSDT": 0.2},
        prev_level="HIGH",
        decision_state="TREND_MEDIUM",
    )
    assert plan.lifecycle == "REDUCING"
    assert plan.drop_symbols
    assert "BTCUSDT" not in plan.drop_symbols


def test_btc_giveback_below_2pct_does_not_exit():
    eng = TrendEngine()
    m = _mandate(
        trend_level="HIGH",
        risk_budget_multiplier=1.0,
        decision_state=DE_TREND_HIGH,
        evidence_snapshot={"btc_return_180s": 0.018, "resonance_ok": True, "volume_ok": True},
    )
    plan = eng.plan_manage(
        m,
        open_symbols=["BTCUSDT", "ETHUSDT"],
        invalid=False,
        reverse=False,
        decision_state=DE_TREND_HIGH,
    )
    assert plan.exit_all is False
    assert plan.lifecycle != "EXITING"


def test_invalidation_exits_all():
    eng = TrendEngine()
    m = _mandate(decision_state="TRANSITION")
    plan = eng.plan_manage(m, open_symbols=["BTCUSDT"], invalid=True, decision_state="TRANSITION")
    assert plan.exit_all is True


def test_non_trend_window_does_not_plan():
    from engine.orthogonal.decision_engine import DE_MR
    from engine.orthogonal.major_trend import MT_IDLE, MajorTrendSnapshot

    de = DecisionEngine()
    snap = MajorTrendSnapshot(
        data_ok=True,
        impulse_ok=False,
        resonance_ok=False,
        volume_ok=False,
        state=MT_IDLE,
        direction="",
        event_id="",
    )
    dec = de.step(snap, data_ready=True, as_of_ms=1)
    assert dec.state == DE_MR
    assert mandate_from_decision(dec) is None
    eng = TrendEngine()
    plan = eng.plan_entry(None, _universe())
    assert plan.ok is False


def test_high_follow_through_not_same_as_fast():
    eng = TrendEngine()
    m = _mandate(
        trend_level="HIGH",
        risk_budget_multiplier=1.0,
        leverage_cap_multiplier=1.0,
        max_symbols=4,
        decision_state=DE_TREND_HIGH,
    )
    fast = eng.plan_entry(m, _universe(), equity=10_000.0, available_balance=10_000.0)
    eng.commit_stage(m.trend_event_id, STAGE_FAST, fast.legs)
    assert eng.next_add_stage(m.trend_event_id, "HIGH") == STAGE_FOLLOW
    add = eng.plan_add(
        m,
        _universe(),
        stage=STAGE_FOLLOW,
        cluster_upnl=20.0,
        protections_ok=True,
        remaining_budget=0.50,
        resonance_ok=True,
        volume_ok=True,
        btc_giveback=False,
        equity=10_000.0,
        available_balance=10_000.0,
    )
    assert add.ok
    used = sum(lg.risk_budget_used for lg in add.legs)
    assert abs(used - 0.80) < 1e-6


def test_trend_modules_do_not_call_4h_mr():
    import engine.trend.engine as te
    import engine.trend.ranker as rk
    import engine.trend.live_runner as lr
    import engine.live.major_trend_loop as loop

    for mod in (te, rk, lr):
        src = inspect.getsource(mod)
        assert "_check_signal" not in src
        assert "trend_continuation" not in src
        assert "evaluate_mr_open" not in src
    loop_src = inspect.getsource(loop)
    assert "emit_fast_probes" not in loop_src
    assert "run_trend_engine_tick" in loop_src


def test_reset_helper():
    reset_trend_engine_for_tests()
    assert STAGE_PULLBACK
