from engine.exit_guards import (
    active_btc_side,
    btc_reversal_action,
    btc_reversal_force_exit_min_hold_bars,
    btc_reversal_min_hold_bars,
    counter_trend_be_min_r,
    effective_margin_exit_cap,
    ghost_guard_action,
    ghost_guard_exempt_omega,
    is_explicit_opposite,
    live_margin_loss_exit_ratio,
)


def test_flat_is_not_opposite_to_long():
    assert is_explicit_opposite("LONG", "FLAT") is False
    assert is_explicit_opposite("LONG", "NONE") is False
    assert is_explicit_opposite("LONG", "") is False
    assert is_explicit_opposite("SHORT", "FLAT") is False


def test_explicit_long_vs_short():
    assert is_explicit_opposite("LONG", "SHORT") is True
    assert is_explicit_opposite("SHORT", "LONG") is True
    assert is_explicit_opposite("LONG", "LONG") is False
    assert is_explicit_opposite("BUY", "SELL") is True


def test_active_btc_side_prefers_position():
    assert active_btc_side(position="SHORT", direction="LONG") == "SHORT"
    assert active_btc_side(position="NONE", direction="LONG") == "LONG"
    assert active_btc_side(position="NONE", direction="FLAT") == "FLAT"


def test_ghost_guard_waits_for_confirm_on_loser():
    assert ghost_guard_action(divergence_bars=1, confirm_bars=3, current_r=-0.2, omega=0.8) == "none"
    assert ghost_guard_action(divergence_bars=2, confirm_bars=3, current_r=-0.2, omega=0.8) == "none"
    assert ghost_guard_action(divergence_bars=3, confirm_bars=3, current_r=-0.2, omega=0.8) == "exit"


def test_ghost_guard_tightens_winner_immediately():
    assert ghost_guard_action(divergence_bars=1, confirm_bars=3, current_r=0.4, omega=0.8) == "tighten"


def test_ghost_guard_omega_exempt():
    assert ghost_guard_action(divergence_bars=5, confirm_bars=3, current_r=-0.5, omega=1.6) == "none"


def test_live_margin_cap_default(monkeypatch):
    monkeypatch.delenv("V5_LIVE_MARGIN_LOSS_EXIT_PCT", raising=False)
    assert live_margin_loss_exit_ratio() == 0.30
    monkeypatch.setenv("V5_LIVE_MARGIN_LOSS_EXIT_PCT", "0")
    assert live_margin_loss_exit_ratio() == 0.0
    monkeypatch.setenv("V5_LIVE_MARGIN_LOSS_EXIT_PCT", "0.25")
    assert live_margin_loss_exit_ratio() == 0.25


def test_effective_margin_exit_scales_with_leverage(monkeypatch):
    monkeypatch.setenv("V5_LIVE_MARGIN_LOSS_EXIT_PCT", "0.30")
    monkeypatch.setenv("V5_MARGIN_EXIT_REF_LEVERAGE", "8")
    assert effective_margin_exit_cap(leverage=8, hard_cap=0.6) == 0.30
    assert effective_margin_exit_cap(leverage=20, hard_cap=0.6) == 0.60
    assert effective_margin_exit_cap(leverage=30, hard_cap=0.6) == 0.60
    monkeypatch.setenv("V5_LIVE_MARGIN_LOSS_EXIT_PCT", "0")
    assert effective_margin_exit_cap(leverage=20, hard_cap=0.6) == 0.0


def test_ghost_guard_exempt_default_allows_sa_entries(monkeypatch):
    monkeypatch.delenv("V5_GHOST_GUARD_EXEMPT_OMEGA", raising=False)
    assert ghost_guard_exempt_omega() == 8.0
    assert ghost_guard_action(
        divergence_bars=5, confirm_bars=3, current_r=-0.5, omega=3.8, exempt_omega=8.0
    ) == "exit"
    assert ghost_guard_action(
        divergence_bars=5, confirm_bars=3, current_r=-0.5, omega=9.0, exempt_omega=8.0
    ) == "none"


def test_btc_reversal_defaults(monkeypatch):
    monkeypatch.delenv("V5_BTC_REVERSAL_MIN_HOLD_BARS", raising=False)
    monkeypatch.delenv("V5_BTC_REVERSAL_FORCE_EXIT_MIN_HOLD_BARS", raising=False)
    monkeypatch.delenv("V5_COUNTER_TREND_BE_MIN_R", raising=False)
    assert btc_reversal_min_hold_bars() == 8
    assert btc_reversal_force_exit_min_hold_bars() == 20
    assert counter_trend_be_min_r() == 0.3


def test_btc_reversal_hold_gate_skips_scratch():
    assert btc_reversal_action(hold_bars=1, current_r=-0.1, min_hold_bars=8, force_exit_min_hold_bars=20) == "none"
    assert btc_reversal_action(hold_bars=7, current_r=-0.4, min_hold_bars=8, force_exit_min_hold_bars=20) == "none"
    assert btc_reversal_action(hold_bars=8, current_r=-0.2, min_hold_bars=8, force_exit_min_hold_bars=20) == "none"
    assert btc_reversal_action(hold_bars=19, current_r=0.0, min_hold_bars=8, force_exit_min_hold_bars=20) == "none"


def test_btc_reversal_force_exit_after_confirm():
    assert btc_reversal_action(hold_bars=20, current_r=-0.2, min_hold_bars=8, force_exit_min_hold_bars=20) == "full_close"
    assert btc_reversal_action(hold_bars=8, current_r=0.2, min_hold_bars=8, force_exit_min_hold_bars=20) == "tighten_be"
    assert btc_reversal_action(hold_bars=8, current_r=0.6, min_hold_bars=8, force_exit_min_hold_bars=20) == "reduce_50"
    assert btc_reversal_action(hold_bars=8, current_r=1.2, min_hold_bars=8, force_exit_min_hold_bars=20) == "reduce_70"
    assert btc_reversal_action(hold_bars=3, current_r=1.2, min_hold_bars=8, force_exit_min_hold_bars=20) == "none"


def test_with_lean_short_holds():
    from engine.exit_guards import hold_with_trend, position_is_with_lean
    assert position_is_with_lean("SHORT", lean="DOWN") is True
    assert position_is_with_lean("LONG", lean="DOWN") is False
    assert position_is_with_lean("LONG", lean="UP") is True
    assert hold_with_trend("SHORT", lean="DOWN") is True
    assert hold_with_trend("LONG", lean="DOWN") is False
