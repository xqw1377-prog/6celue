"""P3.8 coverage gap matrix and selection comparator."""
from __future__ import annotations

from engine.three_early_shadow.p37_selection import margin_passes, SELECTION_MARGIN
from engine.three_early_shadow.p38_coverage import full_macro_coverage_status, gap_summary
from engine.three_early_shadow.p38_score_decomposition import wilson_ci


def test_margin_passes_frozen_comparator():
    assert margin_passes(0.050) is False
    assert margin_passes(0.0505) is True
    assert margin_passes(0.0499) is False
    assert SELECTION_MARGIN == 0.050


def test_full_macro_coverage_fail():
    rows = [
        {"side": "UP", "eligible_for_full_candidate_evaluation": True},
        {"side": "DOWN", "eligible_for_full_candidate_evaluation": False},
    ]
    cov = full_macro_coverage_status(rows)
    assert cov["status"] == "FULL_FEATURE_MACRO_COVERAGE_FAIL"


def test_gap_summary_blocking_counts():
    rows = [
        {"blocking_dimensions": ["core_pool", "dynamic_breadth"]},
        {"blocking_dimensions": ["core_pool"]},
    ]
    s = gap_summary(rows)
    assert s["blocking_dimension_counts"]["core_pool"] == 2


def test_wilson_ci():
    lo, hi = wilson_ci(8, 10)
    assert lo is not None and hi is not None and lo < hi
