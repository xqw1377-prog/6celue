"""P3.2 Arm fix and strength split shadow revision."""
from __future__ import annotations

import json
from pathlib import Path

from engine.three_early_shadow.p3_replay import checkpoint_range, load_cross_market, parse_utc_ms
from engine.three_early_shadow.p32_path_time import audit_path_times
from engine.three_early_shadow.p32_replay import (
    P32Flags,
    ReplayState,
    load_p32_preregistration,
    run_timeline_p32,
)

T_2030 = 1_789_043_400_000
T_2045 = 1_789_044_300_000
T_2054 = 1_789_044_844_466


def test_arm_only_multistep_arms_at_2045():
    prereg = load_p32_preregistration()
    cross = load_cross_market()
    tl = run_timeline_p32(
        name="ARM_ONLY",
        checkpoints_ms=[T_2030, T_2045],
        flags=P32Flags.arm_only(),
        cross_rows=cross,
        prereg=prereg,
    )
    cp = tl.checkpoints[-1]
    assert cp.arm_after in {"ARMED", "CONSUMED"} or "PREARMED->ARMED" in "|".join(cp.arm_transitions)


def test_idempotent_duplicate_asof_no_extra_persistence_or_candidate():
    prereg = load_p32_preregistration()
    cross = load_cross_market()
    tl = run_timeline_p32(
        name="IDEM",
        checkpoints_ms=[T_2030, T_2045, T_2045],
        flags=P32Flags.combined(),
        cross_rows=cross,
        prereg=prereg,
        initial_state=ReplayState(),
    )
    assert tl.checkpoints[-2].evidence_persistence == tl.checkpoints[-1].evidence_persistence
    assert sum(1 for c in tl.checkpoints if c.candidate.status == "ENTRY_CANDIDATE") <= 1


def test_combined_arms_without_mandatory_early_entry_at_building():
    prereg = load_p32_preregistration()
    cross = load_cross_market()
    tl = run_timeline_p32(
        name="COMBINED",
        checkpoints_ms=[T_2030, T_2045],
        flags=P32Flags.combined(),
        cross_rows=cross,
        prereg=prereg,
    )
    cp = tl.checkpoints[-1]
    assert cp.arm_after in {"ARMED", "CONSUMED", "PREARMED"}


def test_strength_split_2054_not_downgraded_by_participation_only():
    prereg = load_p32_preregistration()
    cross = load_cross_market()
    points = checkpoint_range(T_2045, T_2054, 15) + [T_2054]
    tl = run_timeline_p32(
        name="STRENGTH",
        checkpoints_ms=points,
        flags=P32Flags.strength_only(),
        cross_rows=cross,
        prereg=prereg,
    )
    at_2054 = next(c for c in tl.checkpoints if c.as_of_ms == T_2054)
    assert at_2054.strength in {"EARLY_CONFIRMED", "CLEAR", "STRONG", "BUILDING"}


def test_path_time_audit_reports_decision_and_market_clocks():
    prereg = load_p32_preregistration()
    cross = load_cross_market()
    from engine.three_early_shadow.p3_replay import group_cross_market
    grouped = group_cross_market(cross)
    audit = audit_path_times(
        "BTCUSDT", grouped["BTCUSDT"], as_of_ms=T_2054, side="DOWN",
        params=prereg["diagnostic_thresholds"],
    )
    assert audit.decision_as_of_ms == T_2054
    assert audit.last_market_bar_close_ms > 0
    assert audit.elapsed_decision_minus_origin_minutes is not None
    if audit.release_origin_registered_at_ms:
        assert audit.elapsed_decision_minus_origin_minutes >= 0


def test_p32_preregistration_freezes_extension_hold():
    prereg = load_p32_preregistration()
    assert prereg["extension_replacement"] == "HOLD"
    assert prereg["live"] == "DENIED"
