"""J1R shadow acceptance: prove L1/L2/L3 before any J2 routing."""
from __future__ import annotations

import json

from engine.orthogonal.constants import ENGINE_MR, ENGINE_NONE
from engine.orthogonal.directional_guard import GUARD_DOWN, GUARD_LOCK, GUARD_OFF, GUARD_UP, GuardSnapshot
from engine.orthogonal.judgment_router import (
    AUDIT_MS,
    L1,
    L2,
    L3,
    RouterFacts,
    JudgmentRouter,
    disagreement_with_p0,
    j1r_metrics,
    tick,
)


def _facts(**kw) -> RouterFacts:
    base = dict(
        as_of_ms=1_500_000,
        fresh=True,
        n_valid=24,
        direction="NONE",
        direction_ratio=0.50,
        median_return=0.0002,
        guard_state=GUARD_OFF,
        btc_role="NEUTRAL_NO_VETO",
    )
    base.update(kw)
    return RouterFacts(**base)


def _run(rows: list[dict]) -> list:
    JudgmentRouter.reset()
    out = []
    for row in rows:
        out.append(tick(_facts(**row)))
    return out


def test_chop_stays_l1_not_flickering_l2_l3():
    t0 = 6_000_000
    rows = []
    for i in range(20):
        ratio = 0.52 if i % 2 == 0 else 0.48
        side = "UP" if ratio > 0.50 else "DOWN"
        rows.append(
            dict(
                as_of_ms=t0 + i * AUDIT_MS,
                direction=side,
                direction_ratio=ratio,
                median_return=0.0004 if side == "UP" else -0.0004,
                htf_pressure_side="NONE",
                htf_pressure_windows=0,
            )
        )
    snaps = _run(rows)
    committed = [s.committed_state for s in snaps]
    assert all(s.committed_level == L1 for s in snaps)
    assert all(s.suggested_entry_engine == ENGINE_MR for s in snaps)
    assert j1r_metrics(snaps)["状态翻转次数"] <= 1
    assert committed[-1] == "L1_RANGE"


def test_slow_up_reaches_l2_then_l3_before_counter_mr():
    t0 = 7_500_000
    rows = []
    for i in range(4):
        rows.append(
            dict(
                as_of_ms=t0 + i * AUDIT_MS,
                direction="UP",
                direction_ratio=0.62,
                median_return=0.006,
                htf_pressure_side="UP",
                htf_pressure_windows=2,
            )
        )
    l3_at = t0 + 4 * AUDIT_MS
    rows.append(
        dict(
            as_of_ms=l3_at,
            direction="UP",
            direction_ratio=0.80,
            median_return=0.011,
            guard_state=GUARD_UP,
        )
    )
    snaps = _run(rows)
    assert snaps[0].observed_level == L2 and snaps[0].committed_level == L1
    assert any(s.committed_level == L2 for s in snaps[:4])
    l3 = next(s for s in snaps if s.committed_state == "L3_DIRECTIONAL_UP")
    assert l3.as_of_ms == l3_at
    assert l3.suggested_entry_engine == ENGINE_MR
    assert l3.suggested_blocked_side == "SHORT"
    first_counter_mr = l3_at + 3 * AUDIT_MS
    m = j1r_metrics(snaps, first_counter_mr_ms=first_counter_mr)
    assert m["L3到达时间"] == l3_at
    assert m["guard_lead_minutes"] > 0


def test_slow_down_reaches_l2_then_l3_before_counter_long():
    t0 = 8_250_000
    rows = []
    for i in range(4):
        rows.append(
            dict(
                as_of_ms=t0 + i * AUDIT_MS,
                direction="DOWN",
                direction_ratio=0.62,
                median_return=-0.006,
                htf_pressure_side="DOWN",
                htf_pressure_windows=2,
            )
        )
    l3_at = t0 + 4 * AUDIT_MS
    rows.append(
        dict(
            as_of_ms=l3_at,
            direction="DOWN",
            direction_ratio=0.83,
            median_return=-0.012,
            guard_state=GUARD_DOWN,
        )
    )
    snaps = _run(rows)
    assert snaps[0].observed_side == "DOWN" and snaps[0].committed_level == L1
    assert any(s.committed_level == L2 for s in snaps)
    l3 = next(s for s in snaps if s.committed_state == "L3_DIRECTIONAL_DOWN")
    assert l3.suggested_blocked_side == "LONG"
    assert l3.suggested_allowed_side == "SHORT"
    first_counter_mr = l3_at + AUDIT_MS
    assert j1r_metrics(snaps, first_counter_mr_ms=first_counter_mr)["guard_lead_minutes"] > 0


def test_fast_reverse_goes_transition_not_direct_flip():
    t0 = 9_000_000
    snaps = _run(
        [
            dict(as_of_ms=t0, direction="DOWN", direction_ratio=0.83, median_return=-0.012, guard_state=GUARD_DOWN),
            dict(as_of_ms=t0 + AUDIT_MS, direction="DOWN", guard_state=GUARD_LOCK),
            dict(
                as_of_ms=t0 + 2 * AUDIT_MS,
                direction="UP",
                direction_ratio=0.80,
                median_return=0.012,
                guard_state=GUARD_UP,
            ),
        ]
    )
    assert snaps[0].committed_state == "L3_DIRECTIONAL_DOWN"
    assert snaps[1].committed_state == "TRANSITION"
    assert snaps[1].suggested_entry_engine == ENGINE_NONE
    assert snaps[2].committed_state == "TRANSITION"
    assert snaps[2].observed_side == "UP"
    assert snaps[2].suggested_entry_engine == ENGINE_NONE
    assert snaps[2].committed_state != "L3_DIRECTIONAL_UP"


def test_fast_reverse_without_p0_lock_still_inserts_transition():
    t0 = 10_500_000
    snaps = _run(
        [
            dict(as_of_ms=t0, direction="DOWN", direction_ratio=0.83, median_return=-0.012, guard_state=GUARD_DOWN),
            dict(
                as_of_ms=t0 + AUDIT_MS,
                direction="UP",
                direction_ratio=0.80,
                median_return=0.012,
                guard_state=GUARD_UP,
            ),
        ]
    )
    assert snaps[0].committed_state == "L3_DIRECTIONAL_DOWN"
    assert snaps[1].committed_state == "TRANSITION"
    assert snaps[1].suggested_entry_engine == ENGINE_NONE


def test_stale_fail_closed_stable():
    t0 = 12_000_000
    snaps = _run(
        [
            dict(as_of_ms=t0, fresh=False, n_valid=8, guard_state="STALE"),
            dict(as_of_ms=t0 + AUDIT_MS, fresh=False, n_valid=8, guard_state="STALE"),
            dict(as_of_ms=t0 + 2 * AUDIT_MS, fresh=False, n_valid=4, guard_state="STALE"),
        ]
    )
    assert all(s.data_freshness == "STALE" for s in snaps)
    assert all(s.suggested_entry_engine == ENGINE_NONE for s in snaps)
    assert all(s.suggested_allowed_side == "NONE" for s in snaps)
    assert j1r_metrics(snaps)["STALE响应时间"] == t0


def test_same_as_of_replay_hash_identical():
    JudgmentRouter.reset()
    f = _facts(
        as_of_ms=1_500_000,
        guard_state=GUARD_DOWN,
        direction="DOWN",
        direction_ratio=0.83,
        median_return=-0.01,
    )
    a = tick(f)
    hashes = {tick(f).result_hash for _ in range(12)}
    assert hashes == {a.result_hash}
    assert all(tick(f).state_since_ms == a.state_since_ms for _ in range(4))


def test_restart_restores_persist_and_does_not_reemit_transition(tmp_path):
    JudgmentRouter.reset()
    t0 = 11_250_000
    s1 = tick(
        _facts(as_of_ms=t0, guard_state=GUARD_DOWN, direction="DOWN", direction_ratio=0.83, median_return=-0.01)
    )
    s2 = tick(
        _facts(
            as_of_ms=t0 + 4 * AUDIT_MS,
            guard_state=GUARD_DOWN,
            direction="DOWN",
            direction_ratio=0.83,
            median_return=-0.01,
        )
    )
    assert s1.transition_event is True
    assert s2.transition_event is False
    dumped = JudgmentRouter.get().dump_dict()
    (tmp_path / "judgment_router_j1.json").write_text(json.dumps(dumped), encoding="utf-8")
    JudgmentRouter.reset()
    status = JudgmentRouter.get().restore_from_dir(tmp_path, now_ms=t0 + 4 * AUDIT_MS)
    assert status == "RESTORED"
    replay = tick(
        _facts(
            as_of_ms=t0 + 4 * AUDIT_MS,
            guard_state=GUARD_DOWN,
            direction="DOWN",
            direction_ratio=0.83,
            median_return=-0.01,
        )
    )
    assert replay.committed_state == "L3_DIRECTIONAL_DOWN"
    assert replay.state_since_ms == s2.state_since_ms
    assert replay.persist_market_ms == s2.persist_market_ms
    assert replay.result_hash == s2.result_hash
    assert replay.transition_event is False
    later = tick(
        _facts(
            as_of_ms=t0 + 5 * AUDIT_MS,
            guard_state=GUARD_DOWN,
            direction="DOWN",
            direction_ratio=0.83,
            median_return=-0.01,
        )
    )
    assert later.state_since_ms == s2.state_since_ms
    assert later.persist_market_ms == s2.persist_market_ms + AUDIT_MS
    assert later.transition_event is False


def test_restart_gap_goes_stale(tmp_path):
    JudgmentRouter.reset()
    t0 = 12_000_000
    tick(_facts(as_of_ms=t0, guard_state=GUARD_DOWN, direction="DOWN", direction_ratio=0.83, median_return=-0.01))
    dumped = JudgmentRouter.get().dump_dict()
    (tmp_path / "judgment_router_j1.json").write_text(json.dumps(dumped), encoding="utf-8")
    JudgmentRouter.reset()
    status = JudgmentRouter.get().restore_from_dir(tmp_path, now_ms=t0 + 200_000)
    assert status == "GAP_STALE"
    snap = JudgmentRouter.get().snapshot()
    assert snap.suggested_entry_engine == ENGINE_NONE
    assert snap.committed_state == "STALE"


def test_p0_j1_disagreement_does_not_override():
    JudgmentRouter.reset()
    j1 = tick(
        _facts(
            as_of_ms=15_000_000,
            guard_state=GUARD_DOWN,
            direction="DOWN",
            direction_ratio=0.83,
            median_return=-0.01,
        )
    )
    p0_off = GuardSnapshot(guard_state=GUARD_OFF, blocked_side="NONE", market_direction="NONE", valid_count=24)
    d = disagreement_with_p0(j1, p0_off)
    assert d["code"] == "P0_J1_DISAGREEMENT"
    assert d["p0_authority"] is True
    assert d["j1_overrides_p0"] is False
    assert d["live_trading_authority"] == "P0_ONLY"
    p0_down = GuardSnapshot(guard_state=GUARD_DOWN, blocked_side="LONG", market_direction="DOWN", valid_count=24)
    d2 = disagreement_with_p0(j1, p0_down)
    assert d2["code"] == ""
    assert j1.grants_entry_permission is False
