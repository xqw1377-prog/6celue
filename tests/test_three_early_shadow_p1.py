"""P1 SIX FIELD SHADOW STATE. No live, no orders, no CHASE_BLOCK claims."""
from __future__ import annotations

from engine.three_early_shadow.arm import arm_transition_allowed, p1_success_path
from engine.three_early_shadow.engine import apply_snapshot
from engine.three_early_shadow.schema import (
    ACTION_NONE,
    ACTION_NORMAL_ENTRY,
    ACTION_PROBE,
    ARM_ARMED,
    ARM_CONSUMED,
    ARM_DISARMED,
    ARM_PREARMED,
    CONTRACT_VERSION,
    GATE_ARM_REQUIRED_FOR_ACTION,
    GATE_ARM_SKIP_ILLEGAL,
    GATE_EARLY_REQUIRED_FOR_NORMAL,
    GATE_EXTENDED_REQUIRES_SCORE,
    GATE_PROBE_NOT_ARM,
    GATE_STALE_NOT_ARMED,
    GATE_ZERO_NO_INTENT,
    PHASE_EXTENDED,
    PHASE_UNKNOWN,
    RISK_MICRO,
    RISK_ZERO,
    SIDE_DOWN,
    SIX_FIELDS,
    STRENGTH_BUILDING,
    THRESHOLD_VERSION,
)


def test_six_fields_are_independent():
    assert SIX_FIELDS == ("regime", "side", "strength", "phase", "arm", "risk_tier")
    ev = apply_snapshot({
        "regime": "TREND",
        "side": "DOWN",
        "strength": "BUILDING",
        "phase": "ACCUMULATING",
        "arm": "PREARMED",
        "risk_tier": "ZERO",
        "data_fresh": True,
        "as_of_ms": 1,
        "transition_reason": "p1_shell",
    })
    st = ev.state
    assert ev.accepted
    assert st.six_tuple() == ("TREND", "DOWN", "BUILDING", "ACCUMULATING", "PREARMED", "ZERO")
    assert st.entry_action == ACTION_NONE
    assert st.contract_version == CONTRACT_VERSION
    assert st.threshold_version == THRESHOLD_VERSION
    assert st.input_hash
    assert st.extension_score is None
    assert st.build_score_up is None
    assert st.build_score_down is None


def test_probe_is_entry_action_not_arm():
    ev = apply_snapshot({"arm": "PROBE", "data_fresh": True, "regime": "TREND", "side": "DOWN"})
    assert not ev.accepted
    assert GATE_PROBE_NOT_ARM in ev.state.guard_results
    assert ev.state.arm != ACTION_PROBE
    assert "PROBE" not in p1_success_path()


def test_arm_success_path_disarmed_prearmed_armed_consumed():
    assert p1_success_path() == (ARM_DISARMED, ARM_PREARMED, ARM_ARMED, ARM_CONSUMED)
    s0 = apply_snapshot({}).state
    assert s0.arm == ARM_DISARMED
    s1 = apply_snapshot({
        "regime": "TREND", "side": SIDE_DOWN, "strength": STRENGTH_BUILDING,
        "phase": "TRIGGER_READY", "arm": ARM_PREARMED, "risk_tier": RISK_ZERO,
        "data_fresh": True, "as_of_ms": 10, "transition_reason": "prearm",
    }, previous=s0).state
    assert s1.arm == ARM_PREARMED
    s2 = apply_snapshot({
        "regime": "TREND", "side": SIDE_DOWN, "strength": "EARLY_CONFIRMED",
        "phase": "RELEASE", "arm": ARM_ARMED, "risk_tier": RISK_MICRO,
        "data_fresh": True, "as_of_ms": 11, "transition_reason": "arm",
    }, previous=s1)
    assert s2.accepted
    assert s2.state.arm == ARM_ARMED
    s3 = apply_snapshot({
        "regime": "TREND", "side": SIDE_DOWN, "strength": "EARLY_CONFIRMED",
        "phase": "RELEASE", "arm": ARM_CONSUMED, "risk_tier": RISK_MICRO,
        "entry_action": ACTION_NONE, "data_fresh": True, "as_of_ms": 12,
        "transition_reason": "consumed_after_submit",
    }, previous=s2.state)
    assert s3.accepted
    assert s3.state.arm == ARM_CONSUMED


def test_prearmed_and_armed_can_immediately_disarm():
    assert arm_transition_allowed(ARM_PREARMED, ARM_DISARMED)[0]
    assert arm_transition_allowed(ARM_ARMED, ARM_DISARMED)[0]


def test_consumed_cannot_directly_rearm():
    ok, reason = arm_transition_allowed(ARM_CONSUMED, ARM_ARMED)
    assert not ok
    assert reason == GATE_ARM_SKIP_ILLEGAL


def test_cannot_skip_to_armed():
    ev = apply_snapshot({
        "regime": "TREND", "side": "DOWN", "arm": ARM_ARMED,
        "data_fresh": True, "risk_tier": RISK_MICRO,
    })
    assert not ev.accepted
    assert GATE_ARM_SKIP_ILLEGAL in ev.state.guard_results
    assert ev.state.arm == ARM_DISARMED


def test_stale_or_unknown_cannot_arm():
    prev = apply_snapshot({
        "regime": "TREND", "side": "DOWN", "arm": ARM_PREARMED, "data_fresh": True,
    }).state
    ev = apply_snapshot({
        "regime": "UNKNOWN", "side": "DOWN", "arm": ARM_ARMED, "data_fresh": True,
    }, previous=prev)
    assert not ev.accepted
    assert GATE_STALE_NOT_ARMED in ev.state.guard_results
    ev2 = apply_snapshot({
        "regime": "TREND", "side": "DOWN", "arm": ARM_ARMED, "data_fresh": False,
    }, previous=prev)
    assert not ev2.accepted
    assert GATE_STALE_NOT_ARMED in ev2.state.guard_results


def test_action_requires_armed_and_nonzero_risk():
    prev = apply_snapshot({
        "regime": "TREND", "side": "DOWN", "arm": ARM_PREARMED, "data_fresh": True,
    }).state
    armed = apply_snapshot({
        "regime": "TREND", "side": "DOWN", "strength": "EARLY_CONFIRMED",
        "arm": ARM_ARMED, "risk_tier": RISK_MICRO, "data_fresh": True,
    }, previous=prev).state
    probe = apply_snapshot({
        "regime": "TREND", "side": "DOWN", "strength": "EARLY_CONFIRMED",
        "arm": ARM_ARMED, "risk_tier": RISK_MICRO, "entry_action": ACTION_PROBE,
        "data_fresh": True, "as_of_ms": 3,
    }, previous=armed)
    assert probe.accepted
    assert probe.state.entry_action == ACTION_PROBE
    no_arm = apply_snapshot({
        "regime": "TREND", "side": "DOWN", "arm": ARM_DISARMED,
        "risk_tier": RISK_MICRO, "entry_action": ACTION_PROBE, "data_fresh": True,
    })
    assert not no_arm.accepted
    assert GATE_ARM_REQUIRED_FOR_ACTION in no_arm.state.guard_results
    assert no_arm.state.entry_action == ACTION_NONE
    zero = apply_snapshot({
        "regime": "TREND", "side": "DOWN", "strength": "EARLY_CONFIRMED",
        "arm": ARM_ARMED, "risk_tier": RISK_ZERO, "entry_action": ACTION_PROBE,
        "data_fresh": True,
    }, previous=prev)
    assert not zero.accepted
    assert GATE_ZERO_NO_INTENT in zero.state.guard_results


def test_normal_entry_requires_early_confirmed():
    prev = apply_snapshot({
        "regime": "TREND", "side": "DOWN", "arm": ARM_PREARMED, "data_fresh": True,
    }).state
    ev = apply_snapshot({
        "regime": "TREND", "side": "DOWN", "strength": "BUILDING",
        "arm": ARM_ARMED, "risk_tier": RISK_MICRO, "entry_action": ACTION_NORMAL_ENTRY,
        "data_fresh": True,
    }, previous=prev)
    assert not ev.accepted
    assert GATE_EARLY_REQUIRED_FOR_NORMAL in ev.state.guard_results


def test_extended_without_score_cannot_be_claimed():
    ev = apply_snapshot({
        "regime": "TREND", "side": "DOWN", "phase": PHASE_EXTENDED,
        "arm": ARM_DISARMED, "data_fresh": True,
    })
    assert not ev.accepted
    assert GATE_EXTENDED_REQUIRES_SCORE in ev.state.guard_results
    assert ev.state.phase == PHASE_UNKNOWN
    assert ev.block_reason != "CHASE_BLOCK"


def test_same_inputs_same_output():
    payload = {
        "regime": "RANGE", "side": "DOWN", "strength": "WEAK",
        "phase": "LATENT", "arm": "PREARMED", "risk_tier": "ZERO",
        "data_fresh": True, "as_of_ms": 1789044660000,
        "transition_reason": "replay",
    }
    a = apply_snapshot(payload)
    b = apply_snapshot(payload)
    assert a.to_dict() == b.to_dict()
    assert a.state.input_hash == b.state.input_hash
    assert a.state.order_intent_id == ""


def test_no_order_intent_on_any_p1_path():
    ev = apply_snapshot({
        "regime": "TREND", "side": "DOWN", "arm": "PREARMED",
        "data_fresh": True, "entry_action": ACTION_PROBE, "risk_tier": RISK_MICRO,
    })
    assert ev.state.order_intent_id == ""
    assert ev.state.entry_action == ACTION_NONE
