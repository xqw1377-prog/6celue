"""P3.1 root-cause diagnostics: Arm, score attribution, path, experiments."""
from __future__ import annotations

import json
from pathlib import Path

from engine.three_early_shadow.p31_arm_diagnosis import (
    advance_arm_same_transaction,
    diagnose_arm_at_checkpoint,
)
from engine.three_early_shadow.p31_experiments import run_experiment_arm_multistep, run_experiment_baseline
from engine.three_early_shadow.p3_replay import checkpoint_range, load_cross_market, load_preregistration

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "analysis" / "three_early_p3_20260911" / "p3_archive_manifest.json"
P31_RESULT = ROOT / "analysis" / "three_early_p31_20260911" / "p31_root_cause_result.json"
T_2045 = 1_789_044_300_000
T_2054 = 1_789_044_844_466


def test_p3_baseline_archive_is_immutable():
    manifest = json.loads(ARCHIVE.read_text(encoding="utf-8"))
    assert manifest["do_not_overwrite"] is True
    assert manifest["artifacts"]["diagnostic_result"]["sha256"] == (
        "606b71aa173061376d3c004ae8b4e70edaf9215aec8ffbad093d33b008a97a30"
    )


def test_arm_multistep_proves_call_frequency_dependency():
    prereg = load_preregistration()
    params = dict(prereg["diagnostic_thresholds"])
    diag = diagnose_arm_at_checkpoint(
        as_of_ms=T_2045,
        arm_before="DISARMED",
        side="DOWN",
        score=72.42268,
        evidence_complete=True,
        evidence_persistence=2,
        params=params,
        registered_support=None,
        registered_resistance=78195.7,
        actual_arm_after="PREARMED",
    )
    assert diag.artificial_one_step_delay is True
    assert diag.arm_after_possible_same_transaction == "ARMED"
    assert "PREARMED->ARMED" in "|".join(diag.multi_pass_arm_sequence)


def test_arm_at_2054_blocked_by_strength_not_extension():
    prereg = load_preregistration()
    diag = diagnose_arm_at_checkpoint(
        as_of_ms=T_2054,
        arm_before="PREARMED",
        side="DOWN",
        score=64.001587,
        evidence_complete=True,
        evidence_persistence=3,
        params=dict(prereg["diagnostic_thresholds"]),
        registered_support=None,
        registered_resistance=78195.7,
        actual_arm_after="PREARMED",
    )
    assert "PREARMED_TO_ARMED:strength_tier" in diag.blocking_reasons


def test_experiment_a_differs_from_baseline_on_incident_window():
    prereg = load_preregistration()
    cross = load_cross_market()
    points = checkpoint_range(T_2045 - 30 * 60 * 1000, T_2054, 15)
    base = run_experiment_baseline(points, cross_rows=cross, prereg=prereg)
    mult = run_experiment_arm_multistep(points, cross_rows=cross, prereg=prereg)
    assert base.first_candidate_ms is None
    assert mult.first_armed_ms == T_2045
    assert mult.first_candidate_ms == T_2045


def test_p31_result_exists_and_marks_regression_only():
    assert P31_RESULT.exists()
    payload = json.loads(P31_RESULT.read_text(encoding="utf-8"))
    assert payload["sample_role"]["incident_20260910"] == "REGRESSION_ONLY"
    assert payload["root_cause_summary"]["arm_artificial_one_step_at_2045"] is True
