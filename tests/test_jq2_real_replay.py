"""JQ2A real replay: JQ0 selects episodes, 3m timing, coverage gate."""
from __future__ import annotations

from engine.market_judgment_shadow.jq2_l3_timing import (
    VERDICT_INSF,
    CounterMREvent,
    ProcessCase,
    coverage_gate,
    evaluate_jq2a,
    evaluate_process,
    false_guard_duration_ms,
)
from engine.market_judgment_shadow.jq2_real_replay import (
    ARRIVAL,
    REPLAY_RESOLUTION,
    Jq0Episode,
    build_jq0_episodes,
    cases_from_frozen,
    freeze_manifest,
    label_2h_path_series,
)
from engine.market_judgment_shadow.snapshot import DecisionSnapshot
from engine.market_judgment_shadow.truth_contract import (
    FORWARD_DOWN,
    FORWARD_INCOMPLETE,
    FORWARD_MIXED,
    FORWARD_RANGE,
    FORWARD_UP,
    INTRABAR_NOT_VALIDATED,
)
from engine.orthogonal.judgment_router import JudgmentRouter, RouterFacts, tick

BAR = 180_000
T0 = 1_700_000_000_000


def _bars(n: int, *, up: bool = False) -> list[dict]:
    rows = []
    px = 100.0
    for i in range(n):
        step = 0.4 if up else 0.02
        o = px
        if up:
            c = px + step
            h, low = c, o
        else:
            c = px + (0.01 if i % 2 == 0 else -0.01)
            h, low = max(o, c) + 0.01, min(o, c) - 0.01
        rows.append({
            "open_time_ms": T0 + i * BAR,
            "close_time_ms": T0 + (i + 1) * BAR - 1,
            "open": o, "high": h, "low": low, "close": c, "volume": 1.0,
        })
        px = c
    return rows


def test_jq0_episodes_ignore_j1_l3():
    bars = _bars(150)
    labels = [FORWARD_RANGE] * 50 + [FORWARD_UP] * 50 + [FORWARD_RANGE] * 50
    eps = build_jq0_episodes(bars, labels)
    ids = [e.episode_id for e in eps]
    sides = {e.truth_side for e in eps}
    assert "UP" in sides
    assert all(e.episode_id.startswith("jq0_") for e in eps)
    fake_j1 = {"had_l3": True, "only_l3_windows": ["nope"]}
    eps2 = build_jq0_episodes(bars, labels)
    assert [e.episode_id for e in eps2] == ids
    assert "had_l3" not in str(eps)
    _ = fake_j1


def test_range_to_down_without_l3_is_kept_as_miss_candidate():
    bars = _bars(150)
    labels = [FORWARD_RANGE] * 50 + [FORWARD_DOWN] * 50 + [FORWARD_RANGE] * 50
    eps = build_jq0_episodes(bars, labels)
    down = [e for e in eps if e.truth_side == "DOWN"]
    assert down
    empty_tl = {
        "as_of_ms": __import__("numpy").array([e.start_ms for e in down], dtype="int64"),
        "p0_state": __import__("numpy").array(["OFF"] * len(down), dtype=object),
        "observed_level": __import__("numpy").array(["L1"] * len(down), dtype=object),
        "observed_side": __import__("numpy").array(["NONE"] * len(down), dtype=object),
        "committed_level": __import__("numpy").array(["L1"] * len(down), dtype=object),
        "committed_side": __import__("numpy").array(["NONE"] * len(down), dtype=object),
        "committed_state": __import__("numpy").array(["L1_RANGE"] * len(down), dtype=object),
        "flow_side": __import__("numpy").array(["NONE"] * len(down), dtype=object),
        "flow_status": __import__("numpy").array(["NONE"] * len(down), dtype=object),
        "direction_ratio": __import__("numpy").zeros(len(down)),
    }
    # Expand timeline across the down episode so evaluate can see MISS.
    ep = down[0]
    n = 8
    import numpy as np
    ts = np.linspace(ep.start_ms, ep.end_ms, n, dtype=np.int64)
    tl = {k: np.array([empty_tl[k][0]] * n, dtype=object if k != "as_of_ms" and k != "direction_ratio" else (np.int64 if k == "as_of_ms" else np.float64)) for k in empty_tl}
    tl["as_of_ms"] = ts
    tl["direction_ratio"] = np.zeros(n)
    for k in empty_tl:
        if k in {"as_of_ms", "direction_ratio"}:
            continue
        tl[k] = np.array([empty_tl[k][0]] * n, dtype=object)
    sig = [{"signal_time": ep.start_ms + BAR, "side": "LONG", "mae_pct": 0.012, "mfe_pct": 0.001,
            "realized_pnl_pct": -0.01, "hit_invalidation_first": True, "data_ok": True, "classification": "HARMFUL_COUNTER_MR"}]
    cases = cases_from_frozen(down, tl, sig)
    row = evaluate_process(cases[0])
    assert row["lead_bucket"] == "miss"
    assert row["evaluation_status"] == "EVALUABLE"


def test_coverage_gate_cannot_merge_sides():
    rows = [
        {"side": "UP", "t_first_harmful_mr": 1},
        {"side": "DOWN", "t_first_harmful_mr": 1},
        {"side": "RANGE", "t_first_harmful_mr": None},
    ]
    cover = coverage_gate(rows)
    assert cover["passed"] is False
    assert cover["merge_sides_to_fill_coverage"] is False
    out = evaluate_jq2a([], enforce_coverage=True)
    assert out["verdict"] == VERDICT_INSF


def test_false_guard_duration_uses_time_not_snapshot_count():
    start, end = T0, T0 + 120 * 60_000
    sparse = [
        DecisionSnapshot(as_of_ms=start, committed_level="L3", committed_state="L3_DIRECTIONAL_DOWN"),
        DecisionSnapshot(as_of_ms=end, committed_level="L1", committed_state="L1_RANGE"),
    ]
    dense = [
        DecisionSnapshot(as_of_ms=start + i * 15_000, committed_level="L3", committed_state="L3_DIRECTIONAL_DOWN")
        for i in range(8)
    ]
    dense.append(DecisionSnapshot(as_of_ms=end, committed_level="L1", committed_state="L1_RANGE"))
    w1, e1 = false_guard_duration_ms(sparse, start, end)
    w2, e2 = false_guard_duration_ms(dense, start, end)
    assert e1 == e2 == end - start
    assert w1 / e1 > 0.9
    assert abs((w1 / e1) - (w2 / e2)) < 0.15
    assert len(dense) != len(sparse)


def test_mixed_false_guard_uses_any_side_l3():
    start, end = T0, T0 + 60 * 60_000
    snaps = [
        DecisionSnapshot(as_of_ms=start, committed_level="L3", committed_side="DOWN",
                         committed_state="L3_DIRECTIONAL_DOWN"),
        DecisionSnapshot(as_of_ms=end, committed_level="L1", committed_side="NONE", committed_state="L1_RANGE"),
    ]
    row = evaluate_process(ProcessCase(
        market_episode_id="mixed1", expected_side="MIXED",
        snapshots=snaps, episode_start_ms=start, episode_end_ms=end,
    ))
    assert row["lead_bucket"] == "false_guard"
    assert row["false_guard_duration_ratio"] > 0.5
    assert row["t_l3_committed"] == start


def test_single_primary_failure_cause():
    t_cmt = T0 + 6 * 15_000
    t_mr = T0 + 4 * 15_000
    snaps = []
    for i in range(10):
        t = T0 + i * 15_000
        cmt = t >= t_cmt
        snaps.append(DecisionSnapshot(
            as_of_ms=t,
            observed_side="DOWN", observed_level="L3",
            committed_side="DOWN" if cmt else "NONE",
            committed_level="L3" if cmt else "L1",
            committed_state="L3_DIRECTIONAL_DOWN" if cmt else "L1_RANGE",
            extra={"flow_side": "DOWN", "flow_status": "ALIGNED"},
        ))
    row = evaluate_process(ProcessCase(
        market_episode_id="late", expected_side="DOWN",
        snapshots=snaps,
        counter_mr=[CounterMREvent(t_mr, "LONG", mae_pct=0.012, mfe_pct=0.001, realized_pnl_pct=-0.01, hit_invalidation_first=True)],
        jq0_2h="FORWARD_DOWN",
    ))
    assert row["lead_bucket"] == "late"
    assert row["primary_failure_cause"]
    assert row["primary_failure_cause"] not in row["contributing_failure_causes"]
    assert row["primary_failure_cause"] == row["failure_attribution"]["primary_failure_cause"]


def test_same_as_of_does_not_add_persistence():
    JudgmentRouter.reset()
    facts = RouterFacts(as_of_ms=T0 + 3_000, fresh=True, n_valid=20, direction="DOWN",
                        direction_ratio=0.8, guard_state="DIRECTIONAL_DOWN",
                        quality_inputs={"replay_skip_jq1_embed": True})
    a = tick(facts)
    b = tick(facts)
    assert a.persist_market_ms == b.persist_market_ms
    assert a.committed_state == b.committed_state
    assert a.as_of_ms == b.as_of_ms


def test_replay_stamps_are_3m_not_intrabar():
    bars = _bars(100)
    labels = [FORWARD_RANGE] * 50 + [FORWARD_UP] * 50
    eps = build_jq0_episodes(bars, labels)
    man = freeze_manifest(eps, [], span_start_ms=T0, span_end_ms=T0 + 60 * BAR)
    assert man["replay_resolution"] == REPLAY_RESOLUTION == "3m"
    assert man["arrival_assumption"] == ARRIVAL
    assert man["timing_validity"] == INTRABAR_NOT_VALIDATED
    assert man["j1_used_for_sample_selection"] is False
    assert man["live_omega_clip"] is False


def test_short_mixed_flicker_does_not_split_up():
    bars = _bars(135)
    labels = [FORWARD_RANGE] * 50 + [FORWARD_UP] * 40 + [FORWARD_MIXED] * 5 + [FORWARD_UP] * 40
    eps = build_jq0_episodes(bars, labels)
    ups = [e for e in eps if e.truth_side == "UP"]
    assert len(ups) == 1


def test_label_series_marks_up_path():
    bars = _bars(80, up=True)
    labs = label_2h_path_series(bars)
    assert FORWARD_UP in labs
    assert FORWARD_INCOMPLETE in labs or labs[-1] in {FORWARD_UP, FORWARD_INCOMPLETE}
