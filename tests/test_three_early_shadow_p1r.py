"""P1R: 20:54 incident reproduction. Verdict is INCIDENT_REPRODUCED only."""
from __future__ import annotations

import json
from pathlib import Path

from engine.three_early_shadow.engine import apply_snapshot
from engine.three_early_shadow.incident import (
    IMPULSE_BAR_TS_MS,
    INCIDENT_REPRODUCED,
    INCIDENT_SYMBOLS,
    SIGNAL_CONTRACT,
    SIGNAL_KIND,
    load_incident_fixture,
    reproduce_incident,
)
from engine.three_early_shadow.schema import ACTION_PROBE, GATE_ARM_REQUIRED_FOR_ACTION, PHASE_EXTENDED

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "three_early" / "incident_20260910_2054.json"


def test_incident_fixture_frozen():
    raw = load_incident_fixture(FIXTURE)
    assert raw["impulse_bar_ts_ms"] == IMPULSE_BAR_TS_MS
    symbols = [e["symbol"] for e in raw["events"]]
    assert symbols == ["RENDERUSDT", "LTCUSDT", "OPUSDT"]
    for ev in raw["events"]:
        assert ev["event"] == "INTENT_CREATED"
        assert ev["side"] == "SHORT"
        assert ev["bar_ts_ms"] == IMPULSE_BAR_TS_MS
        assert SIGNAL_KIND in ev["reason"]
        assert SIGNAL_CONTRACT in ev["reason"]


def test_incident_reproduced_not_chase_block():
    rec = reproduce_incident(path=FIXTURE)
    assert rec.verdict == INCIDENT_REPRODUCED
    assert rec.fast_probe_present
    assert rec.symbols == INCIDENT_SYMBOLS
    assert rec.observed_entry_action == ACTION_PROBE
    assert rec.legacy_arm == "ABSENT"
    assert rec.portfolio_entry_arm_present is False
    assert rec.extension_present is False
    assert rec.same_impulse_multi_symbol is True
    assert len(rec.intents) == 3
    blob = json.dumps(rec.to_dict(), ensure_ascii=False)
    assert rec.verdict == INCIDENT_REPRODUCED
    assert '"phase": "EXTENDED"' not in blob
    assert rec.verdict != "CHASE_BLOCK"
    assert "THREE_EARLY_CAPABILITY=NOT_YET_EVALUATED" in rec.notes


def test_same_impulse_authorized_three_symbols():
    rec = reproduce_incident(path=FIXTURE)
    bars = {it.bar_ts_ms for it in rec.intents}
    assert bars == {IMPULSE_BAR_TS_MS}
    assert [it.symbol for it in rec.intents] == list(INCIDENT_SYMBOLS)


def test_legacy_probe_does_not_satisfy_new_arm_contract():
    """Accident fact: live emitted PROBE with no portfolio Arm.

    The old system had no Arm rule. The adapter may default missing Arm to
    DISARMED and say the old intent does not satisfy the new contract; this
    does not claim the old system violated a rule that existed at the time.
    """
    ev = apply_snapshot({
        "regime": "TREND",
        "side": "DOWN",
        "strength": "UNKNOWN",
        "phase": "UNKNOWN",
        "arm": "DISARMED",
        "risk_tier": "MICRO",
        "entry_action": ACTION_PROBE,
        "data_fresh": True,
        "as_of_ms": IMPULSE_BAR_TS_MS,
        "transition_reason": "observed_live_intent",
    })
    assert not ev.accepted
    assert GATE_ARM_REQUIRED_FOR_ACTION in ev.state.guard_results
    assert ev.block_reason != "CHASE_BLOCK"
    assert ev.state.phase != PHASE_EXTENDED
    assert ev.state.extension_score is None


def test_p1r_repeatable():
    a = reproduce_incident(path=FIXTURE).to_dict()
    b = reproduce_incident(path=FIXTURE).to_dict()
    assert a == b
