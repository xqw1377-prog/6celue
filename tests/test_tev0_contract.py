"""TEV0 contract: remaining trend value; TEV denied ≠ P0 live denied."""
from __future__ import annotations

import json
from pathlib import Path

PREREG = Path("tests/fixtures/trend_entry_validity/tev0_preregistration.json")


def _load() -> dict:
    return json.loads(PREREG.read_text(encoding="utf-8"))


def test_tev0_is_pre_registered_not_started():
    obj = _load()
    assert obj["name"] == "TREND_ENTRY_VALIDITY_PROGRAM"
    assert obj["status"] == "PRE-REGISTERED / NOT-STARTED"
    assert obj["started"] is False
    assert obj["first_cut"] == "RECONSTRUCTION_ONLY / NO_GATE"


def test_tev_denied_is_not_p0_live_denied():
    obj = _load()
    auth = obj["authority_split"]
    assert obj["live"] == "DENIED"
    assert obj["grants_entry_permission"] is False
    assert auth["tev_entry_authority"] == "NONE"
    assert auth["tev_live_authority"] == "NONE"
    assert auth["p0_existing_production_authority"] == "UNCHANGED"
    assert auth["v5_regime_router_trend_opens"] == "1 / UNCHANGED"
    assert auth["v5_regime_router_trend_opens_is"] == "EXISTING_PRODUCTION_BEHAVIOR"
    assert auth["v5_regime_router_trend_opens_is_not"] == "TEV-APPROVED"
    assert auth["tev_live_denied_is_not_p0_live_denied"] is True


def test_tev0_question_is_remaining_value_not_direction():
    obj = _load()
    assert "remaining tradable trend" in obj["question"].lower()
    forbidden = {str(x).lower() for x in obj["not_the_question"]}
    assert "is the market down" in forbidden
    assert obj["do_not_reward"] == "earlier correct direction without remaining entry value"


def test_tev0_does_not_inherit_jq_or_mp():
    obj = _load()
    assert obj["parent_programs"]["jq"] == "CLOSED"
    assert "CLOSED" in obj["parent_programs"]["mp_early_premise"]
    blocked = {str(x) for x in obj["not_a_continuation_of"]}
    assert "JQ" in blocked
    assert "MP2" in blocked
    assert "THREE_EARLY_OPEN_PERMISSION" in blocked


def test_tev0_three_early_is_observation_only():
    obj = _load()
    assert obj["three_early_role"] == "OBSERVATION ONLY"
    assert obj["three_early_entry_authority"] == "NONE"
    banned = {str(x) for x in obj["three_early_may_not"]}
    assert "OPEN_SHORT" in banned


def test_tev0_stop_if_late_cluster_not_proven():
    obj = _load()
    assert obj["if_not_proven"] == "TEV STOPS"
    assert "THREE EARLY" in obj["if_proven"]
    assert obj["entry_window_status"].startswith("NOT-STARTED")


def test_tev0_slow_drift_stays_risk_budget():
    obj = _load()
    slow = obj["slow_drift_countertrend"]
    assert slow["priority"] == "P0-2"
    assert slow["status"] == "RISK_BUDGET_NOT_PREDICTION"
    assert "V5_WEAK_BIAS_COUNTER_MAX=1" in slow["live_control"]
