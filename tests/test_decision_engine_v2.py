"""DecisionEngine v2: switch + handover only. 4H MR kernel is not invoked."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from engine.orthogonal.btc_shock import BTCShockState
from engine.orthogonal.constants import (
    BREADTH_MIXED,
    ENGINE_MR,
    ENGINE_NONE,
    ENGINE_TREND,
    PHASE_CONFIRMED,
    PHASE_NORMAL,
    PR_RANGE,
    SHOCK_NORMAL,
    SRC_SLOW,
)
from engine.orthogonal.decision_engine import (
    DE_CANDIDATE,
    DE_CLOSING,
    DE_MR,
    DE_SHOCK,
    DE_TRANSITION,
    DE_TREND_HIGH,
    DE_TREND_LOW,
    DE_TREND_MED,
    DecisionEngine,
    PositionView,
    close_client_order_id,
    grade_trend_level,
)
from engine.orthogonal.major_trend import (
    MT_MAJOR_UP,
    MT_SHOCK,
    MT_TRANSITION,
    MajorTrendSnapshot,
)
from engine.orthogonal.market_breadth import MarketBreadthState
from engine.orthogonal.portfolio_regime import (
    CoinDistribution,
    PortfolioBridgeState,
    classify_raw_portfolio,
)
from engine.orthogonal.live_gate import evaluate_new_open
from engine.orthogonal.permission import OrthogonalPermission


def _ev(**kw) -> MajorTrendSnapshot:
    d = dict(
        data_ok=True,
        impulse_ok=True,
        resonance_ok=True,
        volume_ok=True,
        state=MT_MAJOR_UP,
        direction="UP",
        event_id="trend_up_1",
        btc_return_180s=0.021,
        ready_symbols=23,
        aligned_symbols=("ETHUSDT", "SOLUSDT"),
        aligned_count=18,
        align_ratio=0.78,
        market_median_return=0.009,
        btc_volume_ratio=3.2,
        market_volume_ratio=2.6,
        same_side_vol_share=0.70,
        just_confirmed=True,
        new_event=True,
    )
    d.update(kw)
    return MajorTrendSnapshot(**d)


def test_no_resonance_must_not_switch_trend():
    de = DecisionEngine()
    snap = _ev(state=MT_SHOCK, resonance_ok=False, volume_ok=False, just_confirmed=False, new_event=True)
    dec = de.step(snap, data_ready=True, as_of_ms=1)
    assert dec.engine != ENGINE_TREND
    assert dec.state in {DE_SHOCK, DE_CANDIDATE}


def test_resonance_without_volume_must_not_switch_trend():
    de = DecisionEngine()
    snap = _ev(state=MT_TRANSITION, volume_ok=False, just_confirmed=False)
    dec = de.step(snap, data_ready=True, as_of_ms=1)
    assert dec.engine != ENGINE_TREND
    assert dec.state == DE_CANDIDATE


def test_three_factors_persist_trend_within_seconds():
    de = DecisionEngine()
    dec = de.step(_ev(), data_ready=True, as_of_ms=1_000)
    assert dec.engine == ENGINE_TREND
    assert dec.state in {DE_TREND_LOW, DE_TREND_MED, DE_TREND_HIGH}
    assert dec.decision_id.startswith("pd_")
    assert dec.trend_event_id == "trend_up_1"


def test_mr_new_opens_stop_after_confirm():
    de = DecisionEngine()
    dec = de.step(_ev(), as_of_ms=1)
    assert dec.engine != ENGINE_MR
    assert dec.mr_pending_policy == "CANCEL_ALL"


def test_flat_book_marks_barrier_passed():
    de = DecisionEngine()
    dec = de.step(_ev(), positions=[], as_of_ms=1)
    assert dec.state in {DE_TREND_LOW, DE_TREND_MED, DE_TREND_HIGH}
    assert dec.close_barrier == "PASSED"
    from engine.trend.mandate import mandate_from_decision, mandate_ready
    m = mandate_from_decision(dec)
    ok, why = mandate_ready(m)
    assert ok, why


def test_opposite_positions_require_close_barrier():
    de = DecisionEngine()
    shorts = [PositionView("XMRUSDT", "SHORT", 2.0, origin_engine="MR")]
    dec = de.step(_ev(), positions=shorts, as_of_ms=1)
    assert dec.state == DE_CLOSING
    assert dec.engine == ENGINE_NONE
    assert dec.close_barrier == "REQUIRED"
    assert dec.opposite_position_policy == "CLOSE_ALL"
    assert de.barrier.pending_symbols == ("XMRUSDT",)
    assert de.barrier.allows_trend_opens() is False


def test_barrier_blocks_live_gate_trend_open():
    from engine.orthogonal.runtime import get_runtime, reset_runtime_for_tests
    reset_runtime_for_tests()
    rt = get_runtime()
    shorts = [PositionView("ETHUSDT", "SHORT", 1.0, origin_engine="MR")]
    dec = rt.decision.step(_ev(), positions=shorts, as_of_ms=1)
    assert dec.barrier_required()
    perm = OrthogonalPermission(
        allowed_engine=ENGINE_TREND,
        allowed_direction="LONG",
        entry_mode="FAST_PROBE",
        max_position_multiplier=0.12,
        allow_add=False,
        position_directive="HOLD",
        reason_codes=(),
        state_snapshot_version="t",
    )
    ok, why = evaluate_new_open(perm, engine="TREND", side="LONG")
    assert ok is False
    assert "CloseBarrier" in why


def test_unknown_close_keeps_barrier():
    de = DecisionEngine()
    de.step(_ev(), positions=[PositionView("TAOUSDT", "SHORT", 1.0)], as_of_ms=1)
    de.barrier = de.barrier.__class__.from_dict({
        **de.barrier.to_dict(),
        "unknown_symbols": ["TAOUSDT"],
        "pending_symbols": ["TAOUSDT"],
        "required": True,
        "confirmed_flat": False,
    })
    dec = de.step(
        _ev(just_confirmed=False, new_event=False),
        positions=[PositionView("TAOUSDT", "SHORT", 1.0)],
        unknown_symbols=["TAOUSDT"],
        as_of_ms=2,
    )
    assert dec.close_barrier in {"REQUIRED", "UNKNOWN"}
    assert de.barrier.allows_trend_opens() is False


def test_same_direction_adopt_is_explicit():
    from engine.live.decision_handover import adopt_same_direction
    from engine.orthogonal.runtime import reset_runtime_for_tests

    reset_runtime_for_tests()
    de = DecisionEngine()
    dec = de.step(_ev(), as_of_ms=1)
    pos = SimpleNamespace(
        side=SimpleNamespace(value="LONG"),
        origin_engine="MR",
        engine_source="MR",
        owner_engine="MR",
        position_qty=1.0,
    )
    agent = SimpleNamespace(trader=SimpleNamespace(_position=pos, abort_open=lambda **k: None))
    rows = adopt_same_direction({"ETHUSDT": agent}, dec)
    assert rows
    assert rows[0]["event"] == "POSITION_ADOPTED_BY_TREND"
    assert rows[0]["origin_engine"] == "MR"
    assert rows[0]["owner_engine"] == "TREND"
    assert pos.owner_engine == "TREND"
    # idempotent
    assert adopt_same_direction({"ETHUSDT": agent}, dec) == []


def test_same_event_does_not_reissue_decision_id():
    de = DecisionEngine()
    a = de.step(_ev(), as_of_ms=1)
    b = de.step(_ev(just_confirmed=False, new_event=False), as_of_ms=3)
    assert a.decision_id == b.decision_id
    assert a.trend_event_id == b.trend_event_id


def test_impulse_drop_below_2pct_does_not_exit():
    de = DecisionEngine()
    de.step(_ev(), as_of_ms=1)
    held = de.step(
        _ev(
            impulse_ok=False,
            btc_return_180s=0.018,
            just_confirmed=False,
            new_event=False,
            just_exited=False,
        ),
        as_of_ms=30_000,
    )
    assert held.engine == ENGINE_TREND
    assert held.state in {DE_TREND_LOW, DE_TREND_MED, DE_TREND_HIGH}


def test_downgrade_does_not_return_mr():
    de = DecisionEngine()
    de.latch.trend_level = "HIGH"
    de.step(_ev(just_confirmed=True), as_of_ms=1)
    de.latch.trend_level = "HIGH"
    de.latch.state = DE_TREND_HIGH
    weak = _ev(
        align_ratio=0.56,
        aligned_count=10,
        btc_volume_ratio=2.0,
        market_volume_ratio=1.8,
        same_side_vol_share=0.50,
        just_confirmed=False,
        new_event=False,
    )
    dec = de.step(weak, as_of_ms=200_000)
    assert dec.engine != ENGINE_MR
    assert dec.state != DE_MR


def test_reverse_trend_must_close_first():
    de = DecisionEngine()
    de.step(_ev(), positions=[PositionView("ETHUSDT", "LONG", 1.0)], as_of_ms=1)
    down = _ev(
        state="MAJOR_TREND_DOWN",
        direction="DOWN",
        event_id="trend_dn_2",
        btc_return_180s=-0.022,
        just_confirmed=True,
        new_event=True,
        market_median_return=-0.01,
    )
    dec = de.step(down, positions=[PositionView("ETHUSDT", "LONG", 1.0)], as_of_ms=2)
    assert dec.state == DE_CLOSING
    assert dec.direction == "SHORT"
    assert dec.close_barrier == "REQUIRED"
    assert dec.trend_event_id == "trend_dn_2"


def test_invalidation_goes_through_transition_not_mr():
    de = DecisionEngine()
    de.step(_ev(), as_of_ms=1)
    dec = de.step(
        _ev(
            state="IDLE",
            impulse_ok=False,
            just_exited=True,
            just_confirmed=False,
            new_event=False,
            btc_return_180s=0.002,
            align_ratio=0.1,
        ),
        as_of_ms=2,
    )
    assert dec.state in {DE_CLOSING, DE_TRANSITION}
    assert dec.engine != ENGINE_MR


def test_no_three_factors_stays_mr_like_aug28():
    de = DecisionEngine()
    idle = MajorTrendSnapshot(data_ok=True, state="IDLE", impulse_ok=False, as_of_ms=1)
    dec = de.step(idle, data_ready=True, as_of_ms=1)
    assert dec.state == DE_MR
    assert dec.engine == ENGINE_MR


def test_4h_path_unchanged_without_decision():
    """Decision overlay None → original RANGE/MR classify (4H kernel)."""
    raw, src, phase, reasons = classify_raw_portfolio(
        breadth=MarketBreadthState(
            state=BREADTH_MIXED,
            confirmation_source=SRC_SLOW,
            confirmation_phase=PHASE_CONFIRMED,
            n_votes=20,
            n_up=1,
            n_down=0,
            n_neutral=19,
        ),
        shock=BTCShockState(state=SHOCK_NORMAL, phase=PHASE_NORMAL),
        dist=CoinDistribution(n_none=20, n_up=1),
        bridge=PortfolioBridgeState(mixed_confirm_bars=5),
        decision_v2=None,
        major_trend=None,
    )
    assert raw in {PR_RANGE, "TRANSITION"}


def test_close_client_order_id_is_deterministic():
    a = close_client_order_id("major_trend_up_123_abcd", "XMRUSDT")
    b = close_client_order_id("major_trend_up_123_abcd", "XMRUSDT")
    assert a == b
    assert a.startswith("TDC")


def test_high_level_can_skip_low():
    snap = _ev(
        btc_return_180s=0.035,
        align_ratio=0.85,
        aligned_count=20,
        btc_volume_ratio=4.0,
        market_volume_ratio=3.2,
        same_side_vol_share=0.75,
    )
    assert grade_trend_level(snap) == "HIGH"


def test_handover_cancels_all_mr_pending():
    from engine.live.decision_handover import cancel_mr_work

    cleared = []

    class T:
        _pending_signal_side = "SHORT"

        def abort_open(self, *, force: bool = False):
            cleared.append(force)

    de = DecisionEngine()
    dec = de.step(_ev(), as_of_ms=1)
    out = cancel_mr_work({"XMRUSDT": SimpleNamespace(trader=T())}, dec)
    assert out["pending"] == 1
    assert cleared == [True]


def test_candidate_does_not_emit_trend_intents():
    de = DecisionEngine()
    dec = de.step(_ev(state=MT_TRANSITION, volume_ok=False, just_confirmed=False), as_of_ms=1)
    assert dec.engine == ENGINE_NONE
    assert dec.opposite_position_policy != "CLOSE_ALL"


def test_low_emits_20x_exchange_leverage_not_account_floor():
    de = DecisionEngine()
    snap = _ev(
        btc_return_180s=0.021,
        align_ratio=0.50,
        aligned_count=8,
        btc_volume_ratio=1.4,
        market_volume_ratio=1.2,
        same_side_vol_share=0.40,
        market_median_return=0.004,
    )
    dec = de.step(snap, positions=[], as_of_ms=1)
    assert dec.state == DE_TREND_LOW
    assert dec.requested_exchange_leverage == 20
    assert abs(dec.capital_multiplier - 0.30) < 1e-9
    assert abs(dec.risk_budget_multiplier - 0.30) < 1e-9
    assert dec.entry_stage_multiplier == 1.0
    assert dec.minimum_exchange_leverage == 20
    assert dec.required_liquidation_buffer_ratio >= 2.0
    assert dec.max_symbols == 2


def test_high_emits_50x_and_half_first_layer():
    de = DecisionEngine()
    snap = _ev(
        btc_return_180s=0.035,
        align_ratio=0.85,
        aligned_count=20,
        btc_volume_ratio=4.0,
        market_volume_ratio=3.2,
        same_side_vol_share=0.75,
    )
    dec = de.step(snap, positions=[], as_of_ms=1)
    assert dec.state == DE_TREND_HIGH
    assert dec.requested_exchange_leverage == 50
    assert abs(dec.capital_multiplier - 1.0) < 1e-9
    assert dec.entry_stage_multiplier == 0.50
    assert dec.max_symbols == 4
