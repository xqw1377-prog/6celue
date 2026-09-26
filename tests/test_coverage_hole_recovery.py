"""Coverage-hole recovery: a transient bar gap must not latch forever.

Regression: one missed REST poll / flaky init backfill used to set
_COVERAGE_HOLE[sym] permanently (HTF required-window checks keep failing for
the whole lookback), starving breadth coverage -> portfolio UNKNOWN -> all
opens blocked until restart. Recovery clears the hole after N consecutive
clean bars once window validity returns.
"""
from __future__ import annotations

import engine.orthogonal.runtime as rt_mod
from engine.orthogonal.runtime import (
    _COVERAGE_HOLE,
    maybe_record_orthogonal_shadow,
    reset_runtime_for_tests,
)

BAR = 180_000


class _HTF:
    def __init__(self):
        self.window_4h_ok = True
        self.window_8h_ok = True

    def snapshot(self):
        return self


class _Trader:
    def __init__(self):
        self._htf = _HTF()
        self._position = None


class _Bar:
    open = 100.0
    high = 101.0
    low = 99.0
    close = 100.5
    volume = 1000.0
    timestamp = 0


def _feed(symbol: str, ts_ms: int, state_dir, trader) -> None:
    maybe_record_orthogonal_shadow(
        state_dir=state_dir,
        trader=trader,
        symbol=symbol,
        price=100.5,
        bar=_Bar(),
        bar_ts_ms=ts_ms,
        old_decision=None,
    )


def test_hole_latches_on_window_invalid_and_recovers(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_ORTHOGONAL_SHADOW", "1")
    monkeypatch.setenv("V5_ORTHO_HOLE_RECOVERY_BARS", "3")
    reset_runtime_for_tests()

    sym = "RECOVUSDT"
    trader = _Trader()
    t0 = 1_800_000_000

    # Broken required windows (flaky init backfill) -> hole latches immediately.
    trader._htf.window_4h_ok = False
    _feed(sym, t0, tmp_path, trader)
    assert _COVERAGE_HOLE.get(sym) is True

    # While windows stay invalid, contiguous bars do NOT clear the hole.
    for i in range(1, 6):
        _feed(sym, t0 + i * BAR, tmp_path, trader)
        assert _COVERAGE_HOLE.get(sym) is True, f"must stay holed at bar {i} while windows invalid"

    # Windows become valid again (e.g., WINDOW_REPAIR / lookback healed).
    trader._htf.window_4h_ok = True
    ts = t0 + 5 * BAR
    for i in range(1, 3):
        ts += BAR
        _feed(sym, ts, tmp_path, trader)
        assert _COVERAGE_HOLE.get(sym) is True, f"must stay holed at recovery bar {i}"
    ts += BAR
    _feed(sym, ts, tmp_path, trader)
    assert not _COVERAGE_HOLE.get(sym), "hole must clear after N clean bars post-repair"

    # And real votes resume (no longer published as UNKNOWN).
    votes = rt_mod.get_runtime().breadth._votes
    assert str(votes[sym].vote).upper() != "UNKNOWN"


def test_new_event_gap_reholes_and_streak_resets(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_ORTHOGONAL_SHADOW", "1")
    monkeypatch.setenv("V5_ORTHO_HOLE_RECOVERY_BARS", "2")
    reset_runtime_for_tests()

    sym = "FLAPUSDT"
    trader = _Trader()
    t0 = 1_800_000_000

    # Latch via window invalidity, then repair.
    trader._htf.window_4h_ok = False
    _feed(sym, t0, tmp_path, trader)
    assert _COVERAGE_HOLE.get(sym) is True
    trader._htf.window_4h_ok = True
    _feed(sym, t0 + BAR, tmp_path, trader)  # streak 1 (< 2)

    # A large live gap (>15m catch-up allowance) breaks contiguity -> streak resets.
    _feed(sym, t0 + BAR + 20 * BAR, tmp_path, trader)
    assert _COVERAGE_HOLE.get(sym) is True, ">6m event gap must re-hole"

    # Clean run after the second failure clears it again.
    ts = t0 + BAR + 20 * BAR
    for _ in range(2):
        ts += BAR
        _feed(sym, ts, tmp_path, trader)
    assert not _COVERAGE_HOLE.get(sym)


def test_small_catchup_gap_does_not_latch(monkeypatch, tmp_path):
    """Startup catch-up (parquet tip -> first live bar, <=15m) must stay vote-clean."""
    monkeypatch.setenv("V5_ORTHOGONAL_SHADOW", "1")
    monkeypatch.setenv("V5_ORTHO_HOLE_RECOVERY_BARS", "3")
    reset_runtime_for_tests()

    sym = "CATCHUPUSDT"
    trader = _Trader()  # valid windows
    t0 = 1_800_000_000
    _feed(sym, t0, tmp_path, trader)
    _feed(sym, t0 + 4 * BAR, tmp_path, trader)  # 12m jump: allowed catch-up
    assert not _COVERAGE_HOLE.get(sym)
    votes = rt_mod.get_runtime().breadth._votes
    assert str(votes[sym].vote).upper() != "UNKNOWN"


def test_stale_parquet_first_jump_is_startup_catchup(monkeypatch, tmp_path):
    """Restart with hours-stale local tip must not latch STARTUP via a coverage hole."""
    monkeypatch.setenv("V5_ORTHOGONAL_SHADOW", "1")
    monkeypatch.setenv("V5_ORTHO_HOLE_RECOVERY_BARS", "3")
    reset_runtime_for_tests()

    sym = "STALEUSDT"
    trader = _Trader()
    t0 = 1_800_000_000
    _feed(sym, t0, tmp_path, trader)
    _feed(sym, t0 + 342 * BAR, tmp_path, trader)
    assert not _COVERAGE_HOLE.get(sym)
    votes = rt_mod.get_runtime().breadth._votes
    assert str(votes[sym].vote).upper() != "UNKNOWN"


def test_seed_coin_trends_from_warmed_htf():
    from types import SimpleNamespace
    from engine.orthogonal.runtime import seed_coin_trends_from_agents

    reset_runtime_for_tests()
    snap = SimpleNamespace(
        n_4h=18, structure="HHHL", ema50_4h=110.0, ema200_4h=100.0,
        ema_slope_4h=0.01, atr_4h=2.0, last_4h_close=112.0,
        ret_72h=0.04, ret_48h=0.02, ret_24h=0.01,
    )
    trader = SimpleNamespace(_htf=SimpleNamespace(snapshot=lambda: snap))
    n = seed_coin_trends_from_agents({"ETHUSDT": SimpleNamespace(trader=trader)})
    assert n == 1
    st = rt_mod.get_runtime().coin("ETHUSDT").state.state
    assert st in {"UP", "DOWN", "NONE"}


def test_legacy_latch_when_recovery_disabled(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_ORTHOGONAL_SHADOW", "1")
    monkeypatch.setenv("V5_ORTHO_HOLE_RECOVERY_BARS", "0")
    reset_runtime_for_tests()

    sym = "LEGACYUSDT"
    trader = _Trader()
    t0 = 1_800_000_000
    trader._htf.window_4h_ok = False
    _feed(sym, t0, tmp_path, trader)
    assert _COVERAGE_HOLE.get(sym) is True
    trader._htf.window_4h_ok = True
    for i in range(1, 20):
        _feed(sym, t0 + i * BAR, tmp_path, trader)
    assert _COVERAGE_HOLE.get(sym) is True, "recovery disabled => legacy fail-closed"

