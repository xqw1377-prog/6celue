"""P3.5 candidate reachability: warmup, single-door ablation, no-candidate classes."""
from __future__ import annotations

from engine.three_early_shadow.p3_diagnostic import (
    BuildSide,
    CandidateDiagnostic,
    Evidence,
    ExtensionDiagnostic,
    P3Diagnostic,
)
from engine.three_early_shadow.p3_replay import group_cross_market, load_cross_market, load_market_dataset, parse_utc_ms
from engine.three_early_shadow.p35_classify import classify_event
from engine.three_early_shadow.p35_event import load_p35_preregistration
from engine.three_early_shadow.p35_funnel import extract_funnel
from engine.three_early_shadow.p35_warmup import warmup_at
from analysis.three_early.run_p35_reachability import verify_locked_hashes

T_2045 = 1_789_044_300_000


def _cp(
    *,
    strength: str = "WEAK",
    arm_after: str = "DISARMED",
    transitions: tuple[str, ...] = (),
    families: dict[str, bool] | None = None,
    status: str = "NO_CANDIDATE",
    block: tuple[str, ...] = ("ARM_NOT_ARMED",),
    breakout: str = "NONE",
    side: str = "DOWN",
    score_down: float = 10.0,
) -> P3Diagnostic:
    families = families or {"structure": False, "propagation_hold": False, "behavior": False}
    evidence = tuple(
        Evidence(name, side, passed, 0.0, "T", "")
        for name, passed in families.items()
    )
    return P3Diagnostic(
        as_of_ms=1,
        build_up=BuildSide("UP", 1.0, 0.0, 0, 0, {}),
        build_down=BuildSide("DOWN", score_down, 0.2, 0, 0, {}),
        side=side,
        strength=strength,
        phase="LATENT",
        extension=ExtensionDiagnostic(0, 0, "X", 1.0, 1.0, {}),
        evidence=evidence,
        evidence_complete=all(families.values()),
        evidence_persistence=0,
        arm_before="DISARMED",
        arm_after=arm_after,
        arm_transitions=transitions,
        candidate=CandidateDiagnostic(status, "", 0, None, "", "", "EXECUTION_NOT_EVALUATED", block),
        registered_support=None,
        registered_resistance=None,
        operational_breakout=breakout,
        input_hash="x",
    )


def test_p35_pauses_arm_and_extension_selection():
    prereg = load_p35_preregistration()
    assert prereg["arm_selection"] == "INSUFFICIENT_EVIDENCE_PAUSED"
    assert prereg["extension_selection"] == "INSUFFICIENT_EVIDENCE_PAUSED"
    assert prereg["formal_oos_evaluation"] == "HOLD"
    assert prereg["live"] == "DENIED"
    doors = [a["id"] for a in prereg["ablations"]]
    assert doors == [
        "CONTRACT", "RELAX_BUILD", "RELAX_PERSISTENCE",
        "RELAX_STRUCTURE", "RELAX_PROPAGATION", "RELAX_BEHAVIOR", "RELAX_TIME_ALIGN",
    ]
    assert prereg["terminology"]["excursion_spread"].startswith("MFE_pct")
    assert prereg["arm_risk_comparison_prereq"]["PROBE_risk_multiplier"] == "NOT_FROZEN"


def test_p35_locks_p34_hashes():
    prereg = load_p35_preregistration()
    check = verify_locked_hashes(prereg)
    assert check["pass"] is True


def test_classify_reachable_and_five_no_candidate_classes():
    base = dict(scenario={"type": "SHARP_DROP", "side": "DOWN"}, breakout_hits=("DOWN@1",),
                ablation_added={"CONTRACT": 0}, evidence_intersection=0, first_blocker="ARM_NOT_ARMED")
    assert classify_event(
        warmup_complete=True, warmup_notes=(), contract_candidates=1, **base,
    )["class"] == "REACHABLE"
    assert classify_event(
        scenario={"type": "SHARP_DROP", "side": "DOWN"},
        warmup_complete=False, warmup_notes=("insufficient_confirmed_15m",),
        contract_candidates=0, breakout_hits=(), ablation_added={},
        evidence_intersection=0, first_blocker=None,
    )["class"] == "DATA_INSUFFICIENT"
    assert classify_event(
        scenario={"type": "SHARP_DROP", "side": "DOWN"},
        warmup_complete=True, warmup_notes=(), contract_candidates=0,
        breakout_hits=("DOWN@1",), ablation_added={"RELAX_TIME_ALIGN": 1},
        evidence_intersection=0, first_blocker=None,
    )["class"] == "DATA_INSUFFICIENT"
    assert classify_event(
        scenario={"type": "CHOP", "side": "NONE"},
        warmup_complete=True, warmup_notes=(), contract_candidates=0,
        breakout_hits=("UP@1",), ablation_added={"RELAX_BUILD": 1},
        evidence_intersection=0, first_blocker=None, first_funnel_fail="BUILD_GATE",
    )["class"] == "CORRECT_SILENCE"
    assert classify_event(
        scenario={"type": "UNTRIGGERED", "side": "NONE"},
        warmup_complete=True, warmup_notes=(), contract_candidates=0,
        breakout_hits=(), ablation_added={"RELAX_BUILD": 1, "RELAX_PERSISTENCE": 1},
        evidence_intersection=0, first_blocker=None, first_funnel_fail="EARLY_CONFIRMED_GATE",
    )["class"] == "CORRECT_SILENCE"
    assert classify_event(
        scenario={"type": "SLOW_RALLY", "side": "UP"},
        warmup_complete=True, warmup_notes=(), contract_candidates=0,
        breakout_hits=(), ablation_added={}, evidence_intersection=0, first_blocker=None,
    )["class"] == "LABEL_INVALID"
    assert classify_event(
        scenario={"type": "SHARP_DROP", "side": "DOWN"},
        warmup_complete=True, warmup_notes=(), contract_candidates=0,
        breakout_hits=("DOWN@1",), ablation_added={"RELAX_STRUCTURE": 2},
        evidence_intersection=0, first_blocker="MINIMUM_EVIDENCE_INCOMPLETE",
    )["class"] == "RULE_TOO_STRICT"
    assert classify_event(
        scenario={"type": "TRUE_TREND", "side": "UP"},
        warmup_complete=True, warmup_notes=(), contract_candidates=0,
        breakout_hits=("UP@1",), ablation_added={},
        evidence_intersection=5, first_blocker="ARM_NOT_ARMED",
        first_funnel_fail="EARLY_CONFIRMED_GATE",
    )["class"] == "RULE_TOO_STRICT"
    assert classify_event(
        scenario={"type": "SHARP_DROP", "side": "DOWN"},
        warmup_complete=True, warmup_notes=(), contract_candidates=0,
        breakout_hits=("DOWN@1",), ablation_added={},
        evidence_intersection=3, first_blocker="ARM_NOT_ARMED",
        first_funnel_fail="ARM_GATE",
    )["class"] == "IMPLEMENTATION_UNREACHABLE"


def test_funnel_reports_first_door_and_does_not_call_spread_pnl():
    cps = (
        _cp(strength="WEAK"),
        _cp(strength="BUILDING", score_down=50.0, families={"structure": True, "propagation_hold": False, "behavior": True}),
    )
    report = extract_funnel(cps)
    assert report.candidate_count == 0
    assert report.first_funnel_fail == "EVIDENCE_INTERSECTION"
    assert report.peak_score_down == 50.0
    assert report.minutes_building == 15


def test_warmup_incident_has_pre_break_history():
    prereg = load_p35_preregistration()
    grouped = group_cross_market(load_cross_market())
    pressure = load_market_dataset()
    report = warmup_at(
        as_of_ms=T_2045,
        pressure_rows=pressure,
        grouped=grouped,
        params=prereg["warmup"],
    )
    assert report.warmup_complete is True
    assert report.confirmed_4h_bars_available >= 2
    assert report.confirmed_15m_bars_available >= 18
    assert report.cross_market_history_complete is True


def test_chop_start_reports_warmup_flags():
    prereg = load_p35_preregistration()
    grouped = group_cross_market(load_cross_market())
    pressure = load_market_dataset()
    as_of = parse_utc_ms("2026-09-07T08:00:00Z")
    report = warmup_at(
        as_of_ms=as_of,
        pressure_rows=pressure,
        grouped=grouped,
        params=prereg["warmup"],
    )
    assert "warmup_complete" in report.to_dict()
    assert "confirmed_4h_bars_available" in report.to_dict()
    assert "developing_features_available" in report.to_dict()
    assert "cross_market_history_complete" in report.to_dict()
