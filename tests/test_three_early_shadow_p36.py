"""P3.6 canonical corpus: label order, overlap, coverage gates, 20:45 strength close."""
from __future__ import annotations

from engine.three_early_shadow.p36_coverage import coverage_counts, coverage_status
from engine.three_early_shadow.p36_label import label_breakout, structure_at
from engine.three_early_shadow.p36_legacy_p35 import p35_status_overlay
from engine.three_early_shadow.p36_overlap import assign_overlap_groups
from engine.three_early_shadow.p36_schema import COVERAGE_GATES, CanonicalEvent
from engine.three_early_shadow.p36_strength_trace import close_2045_strength


def _bar(i: int, low: float, high: float, close: float) -> dict:
    start = 1_000_000 + i * 15 * 60 * 1000
    return {
        "start_ms": start,
        "end_ms": start + 15 * 60 * 1000,
        "available_at_ms": start + 15 * 60 * 1000 + 1000,
        "open": close,
        "high": high,
        "low": low,
        "close": close,
        "volume": 1.0,
    }


def test_no_trend_without_same_side_breakout():
    bars = [_bar(i, 100.0, 101.0, 100.5) for i in range(40)]
    assert structure_at(bars, 20)["side"] == "NONE"
    assert label_breakout(bars, 20, breadth_against=0.0) is None


def test_down_breakout_can_be_false_break_or_trend():
    bars = [_bar(i, 100.0, 101.0, 100.5) for i in range(20)]
    # break below prior 16-bar low 100
    bars.append(_bar(20, 90.0, 99.0, 90.0))
    for i in range(21, 28):
        bars.append(_bar(i, 99.5, 101.0, 100.6))  # reclaim
    labeled = label_breakout(bars, 20, breadth_against=0.0)
    assert labeled is not None
    assert labeled["operational_side"] == "DOWN"
    assert labeled["event_label"] == "FALSE_BREAK"


def test_overlap_keeps_one_authority():
    a = CanonicalEvent(
        "A", 0, 100, -10, "DOWN", 1.0, 50, None, 100, "TREND", "h", None, "DEV",
    )
    b = CanonicalEvent(
        "B", 50, 150, 0, "UP", 2.0, 80, None, 150, "TREND", "h", None, "DEV",
    )
    out = assign_overlap_groups([a, b])
    labels = {e.event_id: e.event_label for e in out}
    usages = {e.event_id: e.model_usage for e in out}
    assert labels["A"] == "TREND"
    assert labels["B"] == "LABEL_CONFLICTED"
    assert usages["B"] == "EXCLUDED_DEV_OVERLAP"


def test_coverage_gates_not_lowered():
    counts = coverage_counts([])
    status = coverage_status(counts)
    assert status["status"] == "CORPUS_INSUFFICIENT"
    assert status["gates"] == COVERAGE_GATES
    assert status["do_not_lower_gates"] is True
    assert status["missing"]["TREND_UP"] == 10


def test_p35_overlay_marks_conflicts_and_quality_fails():
    assert p35_status_overlay("SLOW_RALLY", "RULE_TOO_STRICT")["status"] == "LABEL_CONFLICTED"
    assert p35_status_overlay("UNTRIGGERED_FLAT", "CORRECT_SILENCE")["status"] == "LABEL_CONFLICTED"
    assert p35_status_overlay("TRUE_TREND_UP_WINDOW", "RULE_TOO_STRICT")["status"] == "LABEL_QUALITY_FAIL"
    assert p35_status_overlay("SHARP_RALLY", "LABEL_INVALID")["status"] == "LABEL_QUALITY_FAIL"
    assert p35_status_overlay("INCIDENT_TRUE_TREND_DOWN", "REACHABLE")["model_usage"] == "REGRESSION"


def test_2045_strength_is_uniquely_determined_by_strength_split():
    out = close_2045_strength()
    assert out["status"] == "CONTRACT_DETERMINED"
    assert out["conclusion_2045"]["P3"] == "EARLY_CONFIRMED"
    assert out["conclusion_2045"]["P32_COMBINED"] == "BUILDING"
    p3 = next(t for t in out["traces"] if t["experiment"] == "P3_BASELINE" and t["as_of_ms"] == 1_789_044_300_000)
    comb = next(t for t in out["traces"] if t["experiment"] == "P32_COMBINED" and t["as_of_ms"] == 1_789_044_300_000)
    assert p3["derived_strength"] == p3["strength"]
    assert comb["derived_strength"] == comb["strength"]
    assert p3["score_name"] == "composite_legacy"
    assert comb["score_name"] == "persistence_axis"
    assert p3["score_used"] >= 70.0
    assert comb["score_used"] < 70.0 or not (comb["clause_evidence_complete"] and comb["clause_persistence"])
