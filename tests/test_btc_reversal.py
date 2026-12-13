"""BTC_REVERSAL_V1 — mid-horizon direction change, not a shock spike."""

from __future__ import annotations

from engine.btc_reversal import (
    DIR_DOWN,
    DIR_UP,
    REL_ADVERSE,
    ST_CAND_DOWN,
    ST_CFD_DOWN,
    ST_CFD_UP,
    ST_CFM_DOWN,
    ST_CFM_UP,
    ST_NONE,
    BtcReversalManager,
    BtcReversalSnapshot,
    blocks_new_open,
    displacement,
    evidence_level,
    local_structure,
    position_exit_action,
    position_relation,
    step_state,
    volume_expansion,
)


def _bar(ts: float, o: float, h: float, l: float, c: float, v: float = 1.0):
    return (ts, o, h, l, c, v)


def _facts(**kw):
    base = {
        "direction": DIR_DOWN,
        "pre_dir": DIR_UP,
        "disp_hit": False,
        "disp_mag": 0.005,
        "struct_full": False,
        "struct_partial": True,
        "vol_ratio": 1.10,
        "breadth": 0.50,
        "propagation": 0.0,
        "ret_3m": 0.0,
        "ret_60m": 0.0,
    }
    base.update(kw)
    return base


def test_candidate_does_not_exit_or_block():
    snap = BtcReversalSnapshot(state=ST_CAND_DOWN, direction=DIR_DOWN, event="NONE")
    assert blocks_new_open("LONG", snap) is False
    assert position_exit_action(side="LONG", current_r=-0.4, hold_bars=20, snap=snap) == "none"


def test_confirming_blocks_adverse_open_only():
    snap = BtcReversalSnapshot(
        state=ST_CFM_DOWN, direction=DIR_DOWN, event="REVERSAL_DOWN", disp_mag=0.012,
    )
    assert blocks_new_open("LONG", snap) is True
    assert blocks_new_open("SHORT", snap) is False
    assert position_exit_action(side="LONG", current_r=-0.4, hold_bars=20, snap=snap) == "none"


def test_confirming_tiny_bounce_does_not_block():
    snap = BtcReversalSnapshot(
        state=ST_CFM_UP, direction=DIR_UP, event="REVERSAL_UP", disp_mag=0.002,
    )
    assert blocks_new_open("SHORT", snap) is False
    assert blocks_new_open("LONG", snap) is False


def test_confirmed_underwater_closes_through_recovery_bar_and_higher_tf():
    snap = BtcReversalSnapshot(
        state=ST_CFD_DOWN, direction=DIR_DOWN, event="REVERSAL_DOWN", rev_grade="NONE",
    )
    assert position_exit_action(
        side="LONG", current_r=-0.32, hold_bars=16, snap=snap, bar_with_position=True,
    ) == "full_close"
    assert position_exit_action(
        side="LONG", current_r=-0.32, hold_bars=16, snap=snap, with_higher_tf=True,
    ) == "full_close"
    up = BtcReversalSnapshot(
        state=ST_CFD_UP, direction=DIR_UP, event="REVERSAL_UP", rev_grade="NONE",
    )
    assert position_exit_action(
        side="SHORT", current_r=-0.32, hold_bars=16, snap=up, bar_with_position=True,
    ) == "full_close"
    assert position_exit_action(
        side="LONG", current_r=-0.32, hold_bars=16, snap=up, with_higher_tf=True,
    ) == "none"


def test_confirmed_underwater_full_close():
    snap = BtcReversalSnapshot(state=ST_CFD_DOWN, direction=DIR_DOWN, event="REVERSAL_DOWN")
    assert position_relation("LONG", DIR_DOWN) == REL_ADVERSE
    assert position_exit_action(side="LONG", current_r=-0.3, hold_bars=20, snap=snap) == "full_close"
    assert position_exit_action(side="SHORT", current_r=-0.3, hold_bars=20, snap=snap) == "none"
    assert position_exit_action(side="LONG", current_r=0.3, hold_bars=20, snap=snap) == "tighten_be"
    assert position_exit_action(side="LONG", current_r=0.7, hold_bars=20, snap=snap) == "reduce_50"
    assert position_exit_action(side="LONG", current_r=-0.3, hold_bars=3, snap=snap) == "none"


def test_same_direction_continuation_is_not_reversal():
    assert evidence_level(_facts(pre_dir=DIR_DOWN, disp_hit=True, struct_full=True, vol_ratio=1.5, breadth=0.8)) == 0


def test_evidence_ladder_no_single_bar_required():
    cand = _facts(disp_hit=False, disp_mag=0.005, struct_partial=True, vol_ratio=1.05, breadth=0.48)
    assert evidence_level(cand) == 1
    cfm = _facts(disp_hit=True, disp_mag=0.011, struct_partial=True, vol_ratio=1.20, breadth=0.58)
    assert evidence_level(cfm) == 2
    # struct + 1.3% mag without H1 1% / 3m 0.5%+reso is not confirmed
    old_cfd = _facts(disp_hit=True, disp_mag=0.013, struct_full=True, vol_ratio=1.40, breadth=0.72)
    assert evidence_level(old_cfd) == 2
    clear_h1 = _facts(ret_60m=0.011, vol_ratio=1.0, breadth=0.4)
    assert evidence_level(clear_h1) == 3
    clear_3m = _facts(ret_3m=0.006, vol_ratio=1.40, breadth=0.72)
    assert evidence_level(clear_3m) == 3


def test_strong_needs_two_pct_hour_or_one_pct_3m_and_resonance_volume():
    from engine.btc_reversal import reversal_grade
    h1_clear = _facts(ret_60m=0.011, vol_ratio=1.0, breadth=0.4)
    assert reversal_grade(h1_clear) == "clear"
    h1_2pct_no_reso = _facts(ret_60m=0.022, vol_ratio=1.0, breadth=0.4)
    assert reversal_grade(h1_2pct_no_reso) == "clear"
    h1_strong = _facts(ret_60m=0.022, vol_ratio=1.40, breadth=0.72)
    assert reversal_grade(h1_strong) == "strong"
    m3_clear = _facts(ret_3m=0.006, vol_ratio=1.40, breadth=0.72)
    assert reversal_grade(m3_clear) == "clear"
    m3_1pct_no_vol = _facts(ret_3m=0.012, vol_ratio=1.0, breadth=0.4)
    assert reversal_grade(m3_1pct_no_vol) == "none"
    m3_strong = _facts(ret_3m=0.012, vol_ratio=1.40, breadth=0.72)
    assert reversal_grade(m3_strong) == "strong"


def test_persistence_required_to_promote():
    facts = _facts(ret_60m=0.012, disp_hit=True, disp_mag=0.012, struct_full=True, vol_ratio=1.40, breadth=0.72)
    st, _ = step_state(ST_NONE, facts, age_s=0.0, consec_fail=0)
    assert st == ST_CAND_DOWN
    st, _ = step_state(ST_CAND_DOWN, facts, age_s=400.0, consec_fail=0)
    assert st == ST_CFM_DOWN
    st, _ = step_state(ST_CFM_DOWN, facts, age_s=800.0, consec_fail=0)
    assert st == ST_CFD_DOWN
    st, _ = step_state(ST_CAND_DOWN, facts, age_s=60.0, consec_fail=0)
    assert st == ST_CAND_DOWN


def test_grind_displacement_without_spike():
    t0 = 1_700_000_000.0
    bars = []
    px = 78_000.0
    # 10 bars bounce to 79_300
    for i in range(10):
        nxt = px + 130.0
        ts = t0 + i * 180
        bars.append(_bar(ts, px, nxt + 10, px - 5, nxt, 100.0))
        px = nxt
    # 12 bars grind down ~0.25-0.35% each, never a single -0.8%
    for i in range(12):
        nxt = px * (0.9970 if i % 2 == 0 else 0.9968)
        ts = t0 + (10 + i) * 180
        bars.append(_bar(ts, px, px + 8, nxt - 6, nxt, 140.0 + i * 12.0))
        px = nxt
    now = bars[-1][0]
    disp = displacement(bars, now=now)
    assert disp["direction"] == DIR_DOWN
    assert disp["hit"] is True
    assert abs(disp["ret_5m"] or 0.0) < 0.008  # no single 5m shock required


def test_structure_lower_high_and_low_break():
    t0 = 1_700_000_000.0
    # Isolated swing high 110, isolated dip 103, lower high 107, then close through 103.
    seq = [
        (100.0, 101.0, 99.5, 100.5, 10),
        (100.5, 102.0, 100.0, 101.5, 10),
        (101.5, 110.0, 107.0, 108.0, 12),
        (108.0, 108.5, 105.0, 106.0, 11),
        (106.0, 106.2, 103.0, 103.5, 11),
        (103.5, 104.5, 103.8, 104.2, 10),
        (104.2, 107.0, 104.0, 106.0, 12),
        (106.0, 106.2, 104.5, 105.0, 13),
        (105.0, 105.2, 104.2, 104.5, 14),
        (104.5, 104.8, 101.0, 101.5, 16),
        (101.5, 102.0, 99.0, 99.5, 18),
        (99.5, 100.0, 98.5, 99.0, 18),
    ]
    bars = [_bar(t0 + i * 180, *row) for i, row in enumerate(seq)]
    st = local_structure(bars)
    assert st["lower_high"] is True
    assert st["low_break"] is True
    assert st["down_full"] is True


def test_volume_expansion_not_spike():
    t0 = 1_700_000_000.0
    bars = []
    px = 100.0
    for i in range(20):
        nxt = px - 0.05
        bars.append(_bar(t0 + i * 180, px, px + 0.1, nxt, nxt, 10.0))
        px = nxt
    for i in range(10):
        nxt = px - 0.15
        bars.append(_bar(t0 + (20 + i) * 180, px, px + 0.05, nxt, nxt, 16.0))
        px = nxt
    ratio = volume_expansion(bars, DIR_DOWN)
    assert ratio >= 1.3


def test_manager_insufficient_bars_is_none():
    BtcReversalManager.reset()
    snap = BtcReversalManager.get().evaluate(ts=1_700_000_000, force=True)
    assert snap.state == ST_NONE
    assert snap.reason == "insufficient_btc_bars"
    BtcReversalManager.reset()


def test_throttled_evaluate_bumps_snapshot_ts():
    """Heartbeat re-evaluate inside obs window must not go SNAPSHOT_STALE."""
    import time
    from engine.live.fact_snapshot import snapshot_is_fresh

    BtcReversalManager.reset()
    mgr = BtcReversalManager.get()
    t0 = time.time() - 10.0
    mgr._snap.ts = t0
    mgr._last_obs_ts = t0
    mgr._state_since = t0
    now = t0 + 50.0
    snap = mgr.evaluate(ts=now, force=False)
    assert snap.ts == now
    ok, why = snapshot_is_fresh(snap, now=now, ttl_s=180.0)
    assert ok, why
    BtcReversalManager.reset()


def test_disabled_never_acts(monkeypatch):
    monkeypatch.setenv("V5_BTC_REVERSAL_ENABLE", "0")
    snap = BtcReversalSnapshot(state=ST_CFD_DOWN, direction=DIR_DOWN, event="REVERSAL_DOWN")
    assert position_exit_action(side="LONG", current_r=-1.0, hold_bars=30, snap=snap) == "none"
    assert blocks_new_open("LONG", snap) is False
    monkeypatch.delenv("V5_BTC_REVERSAL_ENABLE", raising=False)


def test_state_does_not_read_position_fields():
    """Contract: detector facts are market-only."""
    import inspect
    from engine import btc_reversal as mod
    src = inspect.getsource(mod)
    assert "unrealized" not in src
    assert "position_qty" not in src
    assert "OpenPosition" not in src
