"""P3 trend/candidate diagnostics remain causal and shadow-only."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import engine.three_early_shadow.p3_replay as replay
from engine.three_early_shadow.p3_diagnostic import (
    ENTRY_CANDIDATE,
    EXECUTION_NOT_EVALUATED,
    NO_CANDIDATE,
    CrossMarketBar,
    Evidence,
    ExtensionDiagnostic,
)
from engine.three_early_shadow.p3_replay import (
    CROSS_DATASET,
    CROSS_MANIFEST,
    PREREG_PATH,
    find_false_break_case,
    load_cross_market,
    load_preregistration,
    run_timeline,
    sha256_file,
)

ROOT = Path(__file__).resolve().parents[1]
AS_OF_2054_MS = 1_789_044_844_466


def test_preregistered_data_and_boundaries_are_frozen():
    prereg = load_preregistration()
    manifest = json.loads(CROSS_MANIFEST.read_text(encoding="utf-8"))
    assert sha256_file(CROSS_DATASET) == manifest["dataset_sha256"]
    assert sha256_file(PREREG_PATH) == manifest["preregistration_sha256"]
    assert manifest["symbol_count"] == 24
    assert manifest["replay_mode"] == "DELAY_ASSUMPTION_REPLAY"
    assert prereg["hard_boundaries"]["candidate_output"] == "ENTRY_CANDIDATE_ONLY"
    assert prereg["hard_boundaries"]["legacy_orders_do_not_consume_shadow_arm"] is True
    assert prereg["formal_oos_evaluation"] == "HOLD"
    assert prereg["paper"] == "HOLD"
    assert prereg["live"] == "DENIED"


def _synthetic_raw(*, score: float, complete: bool, extension: float = 10.0):
    evidence = tuple(
        Evidence(
            family=family,
            side=side,
            passed=(side == "DOWN" and complete),
            raw_value=1.0 if side == "DOWN" and complete else 0.0,
            reason_code=f"{side}_{family}_{'PASS' if side == 'DOWN' and complete else 'MISSING'}",
        )
        for side in ("UP", "DOWN")
        for family in ("structure", "propagation", "behavior")
    )
    return {
        "score_up": 5.0,
        "score_down": score,
        "components_up": {"test": 0.0},
        "components_down": {"test": 1.0},
        "side": "DOWN",
        "evidence": evidence,
        "extension": ExtensionDiagnostic(
            raw_score=extension,
            adjusted_score=extension,
            volatility_regime="NORMAL",
            effective_atr=1.0,
            squeeze_release_factor=1.0,
            components={},
        ),
        "support": 90.0,
        "resistance": 110.0,
        "breakout": "NONE",
        "breakout_age": None,
        "btc15_ret": -0.01,
        "current_atr": 1.0,
        "effective_atr": 1.0,
        "input_hash": f"raw-{score}-{complete}-{extension}",
    }


def _run_synthetic(monkeypatch, raws):
    queue = list(raws)
    monkeypatch.setattr(replay, "pressure_snapshot", lambda *args, **kwargs: object())
    monkeypatch.setattr(replay, "raw_diagnostic", lambda **kwargs: queue.pop(0))
    row = SimpleNamespace(arrival_time_ms=1)
    cross = (
        CrossMarketBar("BTCUSDT", 0, 1, 1, 100.0, 101.0, 99.0, 100.0, 1.0),
    )
    return run_timeline(
        name="SYNTHETIC",
        checkpoints_ms=[1_000, 901_000, 1_801_000][:len(raws)],
        cross_rows=cross,
        pressure_rows=(row,),
        prereg=load_preregistration(),
    )


def test_high_score_cannot_bypass_missing_minimum_evidence(monkeypatch):
    timeline = _run_synthetic(monkeypatch, [_synthetic_raw(score=95.0, complete=False)])
    item = timeline.checkpoints[0]
    assert item.strength == "BUILDING"
    assert item.candidate.status == NO_CANDIDATE
    assert "MINIMUM_EVIDENCE_INCOMPLETE" in item.candidate.block_reasons
    assert item.grants_entry_permission is False


def test_own_shadow_candidate_consumes_arm_with_no_execution_order(monkeypatch):
    timeline = _run_synthetic(
        monkeypatch,
        [
            _synthetic_raw(score=60.0, complete=True),
            _synthetic_raw(score=75.0, complete=True),
            _synthetic_raw(score=90.0, complete=True, extension=80.0),
        ],
    )
    emitted = timeline.checkpoints[1]
    assert emitted.candidate.status == ENTRY_CANDIDATE
    assert emitted.candidate.shadow_intent_id.startswith("SHD-")
    assert emitted.candidate.execution_order_id == ""
    assert emitted.candidate.execution_status == EXECUTION_NOT_EVALUATED
    assert "PREARMED->ARMED:MINIMUM_EVIDENCE_PERSISTED" in emitted.arm_transitions
    assert "ARMED->CONSUMED:SHADOW_CANDIDATE_EMITTED" in emitted.arm_transitions
    assert emitted.arm_after == "CONSUMED"
    after = timeline.checkpoints[2]
    assert "EXTENSION_HIGH" in after.candidate.block_reasons
    assert "ARM_CONSUMED" in after.candidate.block_reasons
    assert after.candidate.status == NO_CANDIDATE


def test_actual_replay_is_deterministic_and_never_grants_permission():
    prereg = load_preregistration()
    cross = load_cross_market()
    points = [AS_OF_2054_MS - 24 * 60 * 1000, AS_OF_2054_MS - 9 * 60 * 1000, AS_OF_2054_MS]
    first = run_timeline(name="A", checkpoints_ms=points, cross_rows=cross, prereg=prereg)
    second = run_timeline(name="A", checkpoints_ms=points, cross_rows=cross, prereg=prereg)
    assert [item.to_dict() for item in first.checkpoints] == [
        item.to_dict() for item in second.checkpoints
    ]
    for item in first.checkpoints:
        assert item.grants_entry_permission is False
        assert item.candidate.execution_order_id == ""
        assert item.candidate.execution_status == EXECUTION_NOT_EVALUATED


def test_appending_future_cross_market_data_does_not_repaint():
    prereg = load_preregistration()
    full = load_cross_market()
    past = tuple(row for row in full if row.arrival_time_ms <= AS_OF_2054_MS)
    before = run_timeline(
        name="CAUSAL", checkpoints_ms=[AS_OF_2054_MS], cross_rows=past, prereg=prereg,
    )
    after = run_timeline(
        name="CAUSAL", checkpoints_ms=[AS_OF_2054_MS], cross_rows=full, prereg=prereg,
    )
    assert before.checkpoints[0].to_dict() == after.checkpoints[0].to_dict()
    assert before.checkpoints[0].input_hash == after.checkpoints[0].input_hash


def test_false_break_selector_is_evaluation_only():
    prereg = load_preregistration()
    selected = find_false_break_case(
        load_cross_market(),
        params=prereg["diagnostic_thresholds"],
    )
    assert selected is not None
    assert selected["reclaim_ms"] > selected["breakout_ms"]
    assert selected["selection_role"] == "EVALUATION_LABEL_ONLY"
