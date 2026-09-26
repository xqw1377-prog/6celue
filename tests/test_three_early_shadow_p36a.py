"""P3.6A event independence and leakage repair. No model parameter changes."""
from __future__ import annotations

from engine.three_early_shadow.p36_overlap import assign_overlap_groups
from engine.three_early_shadow.p36_schema import CanonicalEvent, EXCLUDED_DEV_OVERLAP
from engine.three_early_shadow.p36a_coverage import independence_coverage_status
from engine.three_early_shadow.p36a_independence import (
    cluster_events,
    group_clusters,
    independence_report,
    signed_bucket,
)
from engine.three_early_shadow.p36a_sample import SAMPLE_SEED, sample_clusters
from engine.three_early_shadow.p36a_split import assign_cluster_splits, cross_split_leakage


def _ev(
    eid: str,
    obs0: int,
    obs1: int,
    eval_end: int,
    side: str,
    label: str,
    level: float | None = 100.0,
    usage: str = "DEV",
) -> CanonicalEvent:
    return CanonicalEvent(
        eid, obs0, obs1, obs0 - 10, side, level, obs1, None, eval_end, label, "h", None, usage,
    )


def test_hold_oos_renamed_on_observation_overlap():
    out = assign_overlap_groups([
        _ev("A", 0, 100, 100, "DOWN", "TREND"),
        _ev("B", 50, 150, 150, "UP", "TREND"),
    ])
    usages = {e.event_id: e.model_usage for e in out}
    assert usages["B"] == EXCLUDED_DEV_OVERLAP
    assert "HOLD_OOS" not in usages.values()


def test_eval_overlap_clusters_but_keeps_raw_events():
    a = _ev("A", 0, 50, 200, "DOWN", "TREND", 100.0)
    b = _ev("B", 60, 80, 180, "DOWN", "FALSE_BREAK", 101.0)
    assert a.observation_end_ms <= b.observation_start_ms or not (
        a.observation_start_ms < b.observation_end_ms and b.observation_start_ms < a.observation_end_ms
    )
    out = cluster_events([a, b])
    assert len(out) == 2
    assert out[0].event_cluster_id == out[1].event_cluster_id
    assert {e.event_label for e in out} == {"TREND", "FALSE_BREAK"}


def test_observation_inside_other_evaluation_is_same_cluster():
    a = _ev("A", 0, 100, 200, "DOWN", "TREND")
    b = _ev("B", 110, 210, 310, "DOWN", "FALSE_BREAK")
    out = cluster_events([a, b])
    assert out[0].event_cluster_id == out[1].event_cluster_id
    assert out[1].overlap_with_evaluation_window is True


def test_confirmed_chop_resets_level_lineage():
    a = _ev("A", 0, 100, 200, "DOWN", "FALSE_BREAK", 100.0)
    chop = CanonicalEvent(
        "CHOP", 210, 260, 200, "NONE", None, None, None, 260, "CHOP", "h", None, "DEV",
    )
    b = _ev("B", 300, 400, 500, "DOWN", "FALSE_BREAK", 100.05)
    out = cluster_events([a, chop, b])
    ids = {e.event_id: e.event_cluster_id for e in out}
    assert ids["A"] != ids["B"]


def test_same_level_recross_without_reset_is_one_cluster():
    a = _ev("A", 0, 100, 200, "DOWN", "FALSE_BREAK", 100.0)
    b = _ev("B", 250, 350, 450, "DOWN", "FALSE_BREAK", 100.05)
    out = cluster_events([a, b])
    assert out[0].event_cluster_id == out[1].event_cluster_id


def test_group_split_zero_leakage_and_one_split_per_cluster():
    events = cluster_events([
        _ev("A", 0, 100, 200, "DOWN", "TREND"),
        _ev("B", 110, 210, 310, "DOWN", "FALSE_BREAK"),
        _ev("C", 10_000, 10_100, 10_200, "UP", "TREND", 200.0),
        _ev("D", 20_000, 20_100, 20_200, "NONE", "CHOP", None),
    ])
    split = assign_cluster_splits(events, span_start_ms=0, span_end_ms=21_000, train_fraction=0.5)
    leak = cross_split_leakage(split)
    assert leak["cross_split_leakage"] == 0
    groups = group_clusters(split)
    for members in groups.values():
        assert len({e.split for e in members}) == 1


def test_sample_one_per_cluster_is_deterministic():
    gap = 20_000_000
    events = cluster_events([
        _ev(f"T{i}", i * gap, i * gap + 50, i * gap + 200, "DOWN", "TREND", 100.0 + i)
        for i in range(12)
    ] + [
        _ev(f"U{i}", 400_000_000 + i * gap, 400_000_000 + i * gap + 50, 400_000_000 + i * gap + 200, "UP", "TREND", 300.0 + i)
        for i in range(12)
    ])
    first = sample_clusters(events, seed=SAMPLE_SEED, allowed_splits=())
    second = sample_clusters(events, seed=SAMPLE_SEED, allowed_splits=())
    assert first["sample_event_ids"] == second["sample_event_ids"]
    assert first["max_one_per_cluster"] is True
    assert len(set(first["sample_cluster_ids"])) == first["n_selected"]
    assert first["n_selected"] == 16


def test_independence_gate_uses_clusters_not_raw_repeats():
    repeats = cluster_events([
        _ev(f"FB{i}", i * 20, i * 20 + 10, i * 20 + 150, "DOWN", "FALSE_BREAK", 100.0)
        for i in range(20)
    ])
    report = independence_report(repeats)
    assert report["raw_event_count"] == 20
    assert report["independent_cluster_count"] == 1
    status = independence_coverage_status(report)
    assert status["unit"] == "independent_event_cluster"
    assert status["status"] == "INDEPENDENCE_GATE_FAIL"
    assert status["counts"]["FALSE_BREAK"] == 1
    assert status["missing"]["TREND_UP"] == 10


def test_signed_buckets_split_trend_and_false_break():
    assert signed_bucket(_ev("A", 0, 1, 2, "UP", "TREND")) == "TREND_UP"
    assert signed_bucket(_ev("B", 0, 1, 2, "DOWN", "FALSE_BREAK")) == "FALSE_BREAK_DOWN"
    assert signed_bucket(_ev("C", 0, 1, 2, "NONE", "CHOP", None)) == "CHOP"


def test_prereg_matches_frozen_sample_contract():
    import json
    from pathlib import Path

    from engine.three_early_shadow.p36a_sample import SAMPLE_ALGORITHM, SAMPLE_SEED

    prereg = json.loads(
        (Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "three_early" / "p36a_preregistration.json").read_text(
            encoding="utf-8"
        )
    )
    assert prereg["sample"]["algorithm"] == SAMPLE_ALGORITHM
    assert prereg["sample"]["seed"] == SAMPLE_SEED
    assert prereg["hold_oos_retired"] == "EXCLUDED_DEV_OVERLAP"
    assert prereg["p37"] == "HOLD_UNTIL_P36A"
