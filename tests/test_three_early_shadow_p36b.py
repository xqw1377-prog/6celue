"""P3.6B macro/episode hierarchy and dynamic universe."""
from __future__ import annotations

from engine.three_early_shadow.p36_schema import ENTRY_RESET_EVENTS, CanonicalEvent
from engine.three_early_shadow.p36a_independence import cluster_events
from engine.three_early_shadow.p36b_coverage import clustering_verdict, macro_coverage_status
from engine.three_early_shadow.p36b_hierarchy import (
    assign_hierarchy,
    classify_entry_reset,
    macro_regime_report,
)
from engine.three_early_shadow.p36b_split import assign_macro_splits, macro_cross_split_leakage
from engine.three_early_shadow.p36b_universe import eligible_symbols_at, load_symbol_metas


def _ev(
    eid: str,
    obs0: int,
    obs1: int,
    eval_end: int,
    side: str,
    label: str,
    level: float | None = 100.0,
) -> CanonicalEvent:
    return CanonicalEvent(
        eid, obs0, obs1, obs0 - 10, side, level, obs1, None, eval_end, label, "h", None, "DEV",
    )


def test_pullback_reset_creates_entry_episode_not_macro_split():
    a = _ev("T1", 0, 100, 200, "UP", "TREND", 100.0)
    pb = _ev("PB", 120, 180, 280, "UP", "PULLBACK_CONTINUATION", 100.0)
    b = _ev("T2", 300, 400, 500, "UP", "TREND", 101.0)
    clustered = cluster_events([a, pb, b])
    out, diag = assign_hierarchy(clustered)
    by_id = {e.event_id: e for e in out}
    assert by_id["T1"].macro_regime_id == by_id["T2"].macro_regime_id
    assert by_id["T1"].entry_episode_id != by_id["T2"].entry_episode_id
    assert by_id["PB"].reset_event == "confirmed_pullback"
    assert by_id["PB"].entry_episode_id == by_id["T2"].entry_episode_id
    assert diag[0]["entry_episode_count"] == 2


def test_opposite_direction_splits_macro():
    up = _ev("UP1", 0, 100, 200, "UP", "TREND", 100.0)
    down = _ev("DN1", 150, 250, 350, "DOWN", "TREND", 95.0)
    up2 = _ev("UP2", 500, 600, 700, "UP", "TREND", 110.0)
    clustered = cluster_events([up, down, up2])
    out, _ = assign_hierarchy(clustered)
    by_id = {e.event_id: e for e in out}
    assert by_id["UP1"].macro_regime_id != by_id["UP2"].macro_regime_id


def test_new_high_low_same_level_not_entry_reset():
    a = _ev("A", 0, 100, 200, "DOWN", "FALSE_BREAK", 100.0)
    b = _ev("B", 250, 350, 450, "DOWN", "FALSE_BREAK", 100.02)
    clustered = cluster_events([a, b])
    out, _ = assign_hierarchy(clustered)
    assert classify_entry_reset(out[0]) is None


def test_macro_split_same_regime_one_fold():
    a = _ev("T1", 0, 100, 200, "UP", "TREND", 100.0)
    pb = _ev("PB", 120, 180, 280, "UP", "PULLBACK_CONTINUATION", 100.0)
    b = _ev("T2", 300, 400, 500, "UP", "TREND", 101.0)
    clustered = cluster_events([a, pb, b])
    hier, _ = assign_hierarchy(clustered)
    split = assign_macro_splits(hier, span_start_ms=0, span_end_ms=1000, train_fraction=0.5)
    splits = {e.event_id: e.split for e in split}
    assert splits["T1"] == splits["T2"]
    assert macro_cross_split_leakage(split)["cross_split_leakage"] == 0


def test_macro_coverage_gate_uses_macro_not_episode():
    report = macro_regime_report([])
    cov = macro_coverage_status(report)
    assert cov["unit"] == "macro_trend_regime"
    assert cov["status"] == "MACRO_COVERAGE_GATE_FAIL"
    assert "entry_episode_counts" in cov


def test_clustering_verdict_over_merge_signal():
    diag = [{
        "spans_multiple_weeks": True,
        "entry_episode_count": 1,
        "had_confirmed_pullback": True,
        "four_h_band_count": 10,
        "candidate_episode_splits": [{"reset_event": "confirmed_pullback"}],
    }]
    verdict = clustering_verdict(diag, {"macro_trend_up": 2, "macro_trend_down": 4}, raw_up=18, raw_down=14)
    assert verdict == "A_CLUSTERING_OVER_MERGE"


def test_dynamic_universe_uses_as_of_only():
    metas = load_symbol_metas(["BTCUSDT", "ETHUSDT"])
    assert metas
    start = metas["BTCUSDT"].listing_start_ms + 91 * 24 * 60 * 60 * 1000
    eligible = eligible_symbols_at(start, metas, min_history_days=90, min_median_notional=1.0)
    assert "BTCUSDT" in eligible


def test_entry_reset_events_frozen():
    assert "confirmed_pullback" in ENTRY_RESET_EVENTS
    assert "new_registered_structure" in ENTRY_RESET_EVENTS
