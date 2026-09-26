"""P2 pressure ledger: causal daily/4H reconstruction only."""
from __future__ import annotations

import json
from pathlib import Path

from engine.three_early_shadow.p2_replay import (
    MARKET_DATASET,
    MARKET_MANIFEST,
    load_manifest,
    load_market_dataset,
    replay_market_checkpoints,
    sha256_file,
)
from engine.three_early_shadow.pressure import (
    PRESSURE_ALGO_VERSION,
    REPLAY_DELAY_ASSUMPTION,
    TimedBar,
    pressure_snapshot,
)

ROOT = Path(__file__).resolve().parents[1]
INCIDENT = ROOT / "tests" / "fixtures" / "three_early" / "incident_20260910_2054.json"
INCIDENT_SHA256 = "1c2b12e80ba6c43233a5537782ca2c7cbdaed8bb9e4a5b5aa2fc4ff01b21027a"
# 2026-09-10 20:54:04.466 UTC+8: first incident intent observation.
AS_OF_2054_MS = 1_789_044_844_466


def test_incident_fixture_unchanged_and_market_is_separate():
    manifest = load_manifest()
    assert sha256_file(INCIDENT) == INCIDENT_SHA256
    assert manifest["incident_fixture_sha256"] == INCIDENT_SHA256
    assert MARKET_DATASET != INCIDENT
    assert MARKET_MANIFEST != INCIDENT
    assert manifest["linked_incident_id"] == "20260910T2051_2054_FAST_PROBE_SHORT"
    assert sha256_file(MARKET_DATASET) == manifest["dataset_sha256"]


def test_market_fixture_has_long_history_and_declares_delay_assumption():
    manifest = load_manifest()
    assert manifest["source_has_observed_arrival_time"] is False
    assert manifest["replay_mode"] == REPLAY_DELAY_ASSUMPTION
    assert manifest["assumed_arrival_delay_ms"] == 1000
    assert manifest["row_count"] >= 90 * 24 * 20
    assert manifest["coverage_start_ms"] <= AS_OF_2054_MS - 90 * 24 * 60 * 60 * 1000
    assert manifest["formal_thresholds_registered"] is False
    assert manifest["permissions_evaluated"] is False
    assert manifest["three_early_capability"] == "NOT_YET_EVALUATED"
    assert manifest["chase_block_2054"] == "NOT_YET_EVALUATED"


def test_closed_and_developing_bars_are_separate_at_2054():
    snap = replay_market_checkpoints([AS_OF_2054_MS])[0]
    for tf in (snap.daily, snap.four_hour):
        assert tf.confirmed_bar is not None
        assert tf.confirmed_bar.complete
        assert tf.confirmed_bar.bucket_end_ms <= AS_OF_2054_MS
        assert tf.developing_bar is not None
        assert not tf.developing_bar.complete
        assert tf.developing_bar.bucket_start_ms <= AS_OF_2054_MS < tf.developing_bar.bucket_end_ms
        assert tf.developing_bar.last_event_time_ms <= AS_OF_2054_MS
        assert tf.developing_bar.available_at_ms <= AS_OF_2054_MS
        assert tf.confirmed_bar.input_hash != tf.developing_bar.input_hash
    assert snap.daily.developing_bar.source_count < 480
    assert snap.four_hour.developing_bar.source_count < 80


def test_market_and_arrival_clocks_are_both_recorded():
    snap = replay_market_checkpoints([AS_OF_2054_MS])[0]
    for tf in (snap.daily, snap.four_hour):
        assert tf.market_event_time_ms > 0
        assert tf.observed_at_ms > tf.market_event_time_ms
        assert tf.observed_at_ms - tf.market_event_time_ms == 1000
        assert tf.replay_mode == REPLAY_DELAY_ASSUMPTION
        assert tf.arrival_assumption_ms == 1000


def test_pressure_outputs_up_down_level_velocity_duration_and_counterevidence():
    snap = replay_market_checkpoints([AS_OF_2054_MS])[0]
    for tf in (snap.daily, snap.four_hour):
        pressure = tf.confirmed
        assert 0.0 <= pressure.up_level <= 100.0
        assert 0.0 <= pressure.down_level <= 100.0
        assert isinstance(pressure.up_velocity, float)
        assert isinstance(pressure.down_velocity, float)
        assert pressure.duration_windows >= 0
        assert pressure.duration_ms >= 0
        assert isinstance(pressure.counter_evidence, tuple)
        assert set(pressure.components) == {"return", "slope", "structure", "location"}
        assert tf.accumulation_start_ms <= tf.confirmed_bar.bucket_end_ms
        assert tf.pressure_version == PRESSURE_ALGO_VERSION
        assert tf.developing is not None


def test_truncated_and_full_replay_match_at_same_asof():
    bars = load_market_dataset()
    truncated = tuple(bar for bar in bars if bar.arrival_time_ms <= AS_OF_2054_MS)
    full = pressure_snapshot(bars, as_of_ms=AS_OF_2054_MS, arrival_assumption_ms=1000)
    cut = pressure_snapshot(truncated, as_of_ms=AS_OF_2054_MS, arrival_assumption_ms=1000)
    assert full.to_dict() == cut.to_dict()


def test_appending_future_data_does_not_repaint_old_snapshot():
    bars = load_market_dataset()
    past = tuple(bar for bar in bars if bar.arrival_time_ms <= AS_OF_2054_MS)
    future = tuple(bar for bar in bars if bar.arrival_time_ms > AS_OF_2054_MS)
    before = pressure_snapshot(past, as_of_ms=AS_OF_2054_MS, arrival_assumption_ms=1000)
    after = pressure_snapshot(past + future, as_of_ms=AS_OF_2054_MS, arrival_assumption_ms=1000)
    assert before.to_dict() == after.to_dict()
    assert before.input_hash == after.input_hash


def test_checkpoint_order_is_deterministic():
    points = [AS_OF_2054_MS, AS_OF_2054_MS - 15 * 60 * 1000]
    a = replay_market_checkpoints(points)
    b = replay_market_checkpoints(list(reversed(points)))
    assert [x.to_dict() for x in a] == [x.to_dict() for x in b]


def test_p2_does_not_evaluate_permissions_or_chase_block():
    snap = replay_market_checkpoints([AS_OF_2054_MS])[0]
    payload = json.dumps(snap.to_dict(), ensure_ascii=False)
    assert snap.grants_entry_permission is False
    assert snap.order_intent_id == ""
    assert "CHASE_BLOCK" not in payload
    assert "entry_action" not in payload


def test_exact_arrival_mode_is_only_used_when_supplied():
    bar = TimedBar(
        open_time_ms=0,
        close_time_ms=179_999,
        arrival_time_ms=180_100,
        open=1.0,
        high=1.1,
        low=0.9,
        close=1.05,
        volume=1.0,
        arrival_mode="EXACT_ARRIVAL_REPLAY",
    )
    snap = pressure_snapshot([bar], as_of_ms=180_100)
    assert snap.daily.replay_mode == "EXACT_ARRIVAL_REPLAY"
    assert snap.daily.arrival_assumption_ms is None
