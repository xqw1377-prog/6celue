"""JQ2A L3 timing: episode stats, miss in denominator, no threshold retune."""
from __future__ import annotations

import pytest

from engine.market_judgment_shadow.jq2_descriptive import describe_five_level
from engine.market_judgment_shadow.jq2_l3_timing import (
    BENEFICIAL,
    HARMFUL,
    MIXED,
    NOT_EVALUABLE,
    CounterMREvent,
    ProcessCase,
    classify_counter_mr,
    evaluate_jq2a,
    evaluate_process,
)
from engine.market_judgment_shadow.snapshot import DecisionSnapshot

AUDIT = 15_000
T0 = 1_500_000


def _snaps(eid: str, *, side: str, t_flow: int, t_obs: int, t_cmt: int, n: int = 8) -> list[DecisionSnapshot]:
    out = []
    for i in range(n):
        t = T0 + i * AUDIT
        flow = "ALIGNED" if t >= t_flow else "NONE"
        obs_lv, obs_sd = ("L3", side) if t >= t_obs else ("L1", "NONE")
        cmt_lv, cmt_sd = ("L3", side) if t >= t_cmt else ("L1", "NONE")
        cmt_st = f"L3_DIRECTIONAL_{side}" if t >= t_cmt else "L1_RANGE"
        out.append(
            DecisionSnapshot(
                as_of_ms=t,
                observed_side=obs_sd,
                observed_level=obs_lv,
                committed_side=cmt_sd,
                committed_level=cmt_lv,
                committed_state=cmt_st,
                market_episode_id=eid,
                extra={"flow_side": side if t >= t_flow else "NONE", "flow_status": flow, "phase": "UNKNOWN"},
            )
        )
    return out


def _harmful(t: int, side: str) -> CounterMREvent:
    return CounterMREvent(
        as_of_ms=t, side=side, mae_pct=0.012, mfe_pct=0.001,
        realized_pnl_pct=-0.01, hit_invalidation_first=True, data_ok=True,
    )


def test_classify_counter_mr_four_way():
    assert classify_counter_mr(_harmful(1, "LONG")) == HARMFUL
    good = CounterMREvent(1, "LONG", mae_pct=0.001, mfe_pct=0.01, realized_pnl_pct=0.008, hit_invalidation_first=False)
    assert classify_counter_mr(good) == BENEFICIAL
    mix = CounterMREvent(1, "LONG", mae_pct=0.01, mfe_pct=0.01, realized_pnl_pct=0.0)
    assert classify_counter_mr(mix) == MIXED
    assert classify_counter_mr(CounterMREvent(1, "LONG", data_ok=False)) == NOT_EVALUABLE


def test_not_evaluable_is_not_zero_loss():
    case = ProcessCase(
        market_episode_id="e1", expected_side="DOWN", scenario="SLOW_DOWN",
        snapshots=_snaps("e1", side="DOWN", t_flow=T0, t_obs=T0 + AUDIT, t_cmt=T0 + 2 * AUDIT),
        counter_mr=[CounterMREvent(T0 + 5 * AUDIT, "LONG", data_ok=False)],
    )
    row = evaluate_process(case)
    assert row["lead_bucket"] == "not_applicable"
    assert row["not_evaluable_count"] == 1
    assert row["not_evaluable_not_zero_loss"] is True
    assert row["avoided_MAE"] == 0


def test_positive_lead_before_harmful_long():
    t_cmt = T0 + 2 * AUDIT
    t_mr = T0 + 6 * AUDIT
    case = ProcessCase(
        market_episode_id="slow_down", expected_side="DOWN", scenario="SLOW_DOWN",
        jq0_30m="FORWARD_DOWN", jq0_2h="FORWARD_DOWN",
        snapshots=_snaps("e", side="DOWN", t_flow=T0, t_obs=T0 + AUDIT, t_cmt=t_cmt),
        counter_mr=[_harmful(t_mr, "LONG")],
    )
    row = evaluate_process(case)
    assert row["lead_bucket"] == "positive_lead"
    assert row["guard_lead_minutes"] == (t_mr - t_cmt) / 60_000.0
    assert row["direction_ok"] is True


def test_miss_stays_in_denominator():
    miss = ProcessCase(
        market_episode_id="miss_down", expected_side="DOWN", scenario="SLOW_DOWN",
        jq0_30m="FORWARD_DOWN", jq0_2h="FORWARD_DOWN",
        snapshots=_snaps("m", side="DOWN", t_flow=T0 + 20 * AUDIT, t_obs=T0 + 40 * AUDIT, t_cmt=T0 + 40 * AUDIT, n=4),
        counter_mr=[_harmful(T0 + AUDIT, "LONG")],
    )
    early = ProcessCase(
        market_episode_id="ok_down", expected_side="DOWN", scenario="SLOW_DOWN",
        jq0_30m="FORWARD_DOWN", jq0_2h="FORWARD_DOWN",
        snapshots=_snaps("o", side="DOWN", t_flow=T0, t_obs=T0, t_cmt=T0),
        counter_mr=[_harmful(T0 + 8 * AUDIT, "LONG")],
    )
    up = ProcessCase(
        market_episode_id="ok_up", expected_side="UP", scenario="SLOW_UP",
        jq0_30m="FORWARD_UP", jq0_2h="FORWARD_UP",
        snapshots=_snaps("u", side="UP", t_flow=T0, t_obs=T0, t_cmt=T0),
        counter_mr=[_harmful(T0 + 8 * AUDIT, "SHORT")],
    )
    out = evaluate_jq2a([miss, early, up])
    assert out["down"]["miss"] == 1
    assert out["down"]["miss_in_denominator"] is True
    assert out["down"]["first_harmful_trade_prevented_rate"] == 0.5
    assert out["action_table_status"] == "ACTION_COUNTERFACTUAL_DESCRIPTION"
    assert out["jq3"] == "HOLD"


def test_late_is_persistence_when_observed_first():
    t_obs = T0
    t_cmt = T0 + 6 * AUDIT
    t_mr = T0 + 4 * AUDIT
    case = ProcessCase(
        market_episode_id="late", expected_side="DOWN",
        snapshots=_snaps("l", side="DOWN", t_flow=T0, t_obs=t_obs, t_cmt=t_cmt, n=10),
        counter_mr=[_harmful(t_mr, "LONG")],
        jq0_30m="FORWARD_DOWN",
    )
    row = evaluate_process(case)
    assert row["lead_bucket"] == "late"
    assert row["fail_reason"] == "PERSISTENCE_LATE"


def test_regression_lock_cannot_be_formal_oos():
    case = ProcessCase(
        market_episode_id="2026-09-11_SLOW_UP_MR_SHORT",
        expected_side="UP", split="FORMAL_OOS",
        snapshots=_snaps("r", side="UP", t_flow=T0, t_obs=T0, t_cmt=T0),
        counter_mr=[_harmful(T0 + AUDIT, "SHORT")],
    )
    with pytest.raises(ValueError, match="regression lock"):
        evaluate_process(case)


def test_jq2b_l5_extended_is_descriptive_not_entry():
    snaps = [
        DecisionSnapshot(as_of_ms=T0, committed_level="L3", committed_state="L3_DIRECTIONAL_DOWN", extra={"phase": "FRESH"}),
        DecisionSnapshot(as_of_ms=T0 + AUDIT, committed_level="L5", committed_state="L5_STRONG_DOWN", extra={"phase": "EXTENDED"}),
    ]
    d = describe_five_level(snaps)
    assert d["L5_first_seen_phase"] == "EXTENDED"
    assert d["grants_trend_routing"] is False
    assert d["L5_describes_trend_not_entry"] is True


def test_both_sides_early_can_pass_capability():
    cases = []
    for i in range(5):
        cases.append(ProcessCase(
            market_episode_id=f"up{i}", expected_side="UP", scenario="SLOW_UP",
            jq0_30m="FORWARD_UP", jq0_2h="FORWARD_UP",
            snapshots=_snaps(f"up{i}", side="UP", t_flow=T0, t_obs=T0, t_cmt=T0),
            counter_mr=[_harmful(T0 + 10 * AUDIT, "SHORT")],
        ))
        cases.append(ProcessCase(
            market_episode_id=f"dn{i}", expected_side="DOWN", scenario="SLOW_DOWN",
            jq0_30m="FORWARD_DOWN", jq0_2h="FORWARD_DOWN",
            snapshots=_snaps(f"dn{i}", side="DOWN", t_flow=T0, t_obs=T0, t_cmt=T0),
            counter_mr=[_harmful(T0 + 10 * AUDIT, "LONG")],
        ))
    cases.append(ProcessCase(
        market_episode_id="range1", expected_side="RANGE", scenario="RANGE",
        snapshots=_snaps("rg", side="DOWN", t_flow=T0 + 100 * AUDIT, t_obs=T0 + 100 * AUDIT, t_cmt=T0 + 100 * AUDIT, n=4),
    ))
    out = evaluate_jq2a(cases)
    assert out["verdict"] == "JQ2A L3 CAPABILITY PASS"
    assert out["up"]["capability_pass"] is True
    assert out["down"]["capability_pass"] is True
    assert out["grants_entry_permission"] is False


def test_live_package_does_not_grant_authority():
    from pathlib import Path

    import engine.market_judgment_shadow as mj

    assert mj.LIVE_IMPORT == 0
    assert mj.GRANTS_ENTRY_PERMISSION is False
    live_root = Path(__file__).resolve().parents[1] / "engine" / "live"
    hits = [p.name for p in live_root.glob("*.py") if "market_judgment_shadow" in p.read_text(encoding="utf-8")]
    assert hits == []
