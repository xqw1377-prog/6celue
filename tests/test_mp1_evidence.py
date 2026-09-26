"""MP1 PIT evidence packets. No classifier, no score, no gate."""
from __future__ import annotations

import inspect

from engine.mr_premise_shadow import mp1_evidence, mp1_outcome
from engine.mr_premise_shadow.mp1_evidence import FORBIDDEN_EVIDENCE_FIELDS, build_evidence
from engine.mr_premise_shadow.mp1_outcome import build_outcome
from engine.mr_premise_shadow.mp1_series import load_mp1_prereg, premise_sign
from engine.mr_premise_shadow.mp1_tables import assemble_packet, packet_hash, split_tables

BAR = 180_000
T_BASE = 1_700_000_000_000


def _bar(t: int, close: float, *, low: float | None = None, high: float | None = None) -> dict:
    c = float(close)
    return {
        "close_time_ms": t,
        "open": c,
        "high": float(high if high is not None else c + 0.2),
        "low": float(low if low is not None else c - 0.2),
        "close": c,
        "volume": 1.0,
    }


def _walk_long(*, n_warm: int = 90, n_edge: int = 12, future_reclaim: bool = True) -> tuple[list[dict], int]:
    rows = []
    t = T_BASE
    for i in range(n_warm):
        px = 100.0 + (1.5 if i % 2 == 0 else -1.5)
        rows.append(_bar(t, px, low=95.0, high=105.0))
        t += BAR
    for i in range(n_edge):
        px = 91.0 - i * 0.15
        rows.append(_bar(t, px, low=px - 0.4, high=px + 0.3))
        t += BAR
    t0 = rows[-1]["close_time_ms"]
    if future_reclaim:
        for i in range(40):
            c = 92.0 + i * 0.4
            rows.append(_bar(t, c, low=c - 0.2, high=c + 0.8))
            t += BAR
    return rows, t0


def test_mp1_is_not_a_model():
    cfg = load_mp1_prereg()
    assert cfg["composite_score"] == "FORBIDDEN"
    assert cfg["grants_entry_permission"] is False
    assert cfg["enter_mp2"] is False
    assert "classifier" in cfg["mp1_is_not"]
    assert cfg["forbid_post_t0_reclaim_as_evidence"] is True
    assert cfg["reclaim_window"] == "t_touch_to_t0_inclusive"


def test_outcome_module_cannot_see_evidence_builder():
    src = inspect.getsource(mp1_outcome)
    assert "from engine.mr_premise_shadow.mp1_evidence" not in src
    src_ev = inspect.getsource(mp1_evidence)
    assert "build_outcome" not in src_ev
    assert "label_premise_path" not in src_ev


def test_future_reclaim_does_not_enter_evidence():
    bars, t0 = _walk_long(future_reclaim=True)
    ev = build_evidence(episode_id="ETH|LONG|x", symbol="ETHUSDT", side="LONG", t0=t0, bars=bars)
    assert ev["feature_observed_at_max"] <= t0
    assert ev["reclaim"]["uses_post_t0"] is False
    assert ev["t_touch"] is not None
    assert ev["t_touch"] <= t0
    frac = ev["reclaim"].get("reclaim_fraction")
    assert frac is None or frac < 0.5
    for bad in FORBIDDEN_EVIDENCE_FIELDS:
        assert bad not in ev
    bars_no, t0b = _walk_long(future_reclaim=False)
    ev2 = build_evidence(episode_id="ETH|LONG|x", symbol="ETHUSDT", side="LONG", t0=t0b, bars=bars_no)
    assert ev["reclaim"]["reclaim_fraction"] == ev2["reclaim"]["reclaim_fraction"]
    assert ev["boundary_motion"]["raw"] == ev2["boundary_motion"]["raw"]


def test_outcome_can_use_future_and_is_isolated():
    bars, t0 = _walk_long(future_reclaim=True)
    pkt = assemble_packet(
        episode={
            "episode_id": "ETHUSDT|LONG|" + str(t0),
            "symbol": "ETHUSDT",
            "side": "LONG",
            "primary_signal_time": t0,
            "n_raw_signals": 3,
            "primary_signal": {
                "entry_price": 90.0,
                "mae_pct": 0.02,
                "mfe_pct": 0.001,
                "realized_pnl_pct": -0.01,
                "hit_invalidation_first": True,
                "data_ok": True,
            },
        },
        bars=bars,
    )
    ev = pkt["tables"]["mr_premise_evidence_v1"]
    out = pkt["tables"]["mr_premise_outcome_v1"]
    assert "premise_path_outcome" not in ev
    assert out["evaluation_end_at"] > t0
    assert pkt["anchor"]["first_mr_signal_at"] == t0
    assert pkt["grants_entry_permission"] is False
    tables = split_tables([pkt])
    assert set(tables) == {"mr_premise_episode_v1", "mr_premise_evidence_v1", "mr_premise_outcome_v1"}


def test_missing_bars_are_not_zero():
    t0 = T_BASE + 5 * BAR
    bars = [_bar(T_BASE + i * BAR, 100.0) for i in range(6)]
    ev = build_evidence(episode_id="X|LONG|1", symbol="AAAUSDT", side="LONG", t0=t0, bars=bars)
    assert ev["data_quality"]["fill_missing_with_zero"] is False
    assert ev["data_quality"]["overall"] in {"PARTIAL", "NOT_EVALUABLE"}
    assert ev["boundary_motion"]["quality"] in {"PARTIAL", "NOT_EVALUABLE"}
    raw = ev["boundary_motion"].get("raw") or {}
    assert raw.get("mid_move_60m_atr") is None


def test_long_short_sign_symmetry():
    assert premise_sign("LONG") == 1
    assert premise_sign("SHORT") == -1
    long_bars, t0 = _walk_long(future_reclaim=False)
    ev_l = build_evidence(episode_id="L", symbol="ETHUSDT", side="LONG", t0=t0, bars=long_bars)
    short_bars = []
    for b in long_bars:
        mid = 100.0
        c = 2 * mid - float(b["close"])
        h = 2 * mid - float(b["low"])
        lo = 2 * mid - float(b["high"])
        short_bars.append(_bar(int(b["close_time_ms"]), c, low=min(lo, c), high=max(h, c)))
    ev_s = build_evidence(episode_id="S", symbol="ETHUSDT", side="SHORT", t0=t0, bars=short_bars)
    nl = ev_l["boundary_motion"]["direction_normalized"]
    ns = ev_s["boundary_motion"]["direction_normalized"]
    for k in ("mid_move_30m_atr", "edge_move_30m_atr"):
        a, b = nl.get(k), ns.get(k)
        if a is None or b is None:
            continue
        assert abs(a - b) < 0.35
    assert ev_l["premise_direction_sign"] == 1
    assert ev_s["premise_direction_sign"] == -1


def test_packet_is_deterministic():
    bars, t0 = _walk_long(future_reclaim=False)
    ep = {
        "episode_id": "ETHUSDT|LONG|" + str(t0),
        "symbol": "ETHUSDT",
        "side": "LONG",
        "primary_signal_time": t0,
        "n_raw_signals": 1,
        "primary_signal": {"entry_price": 90.5, "data_ok": True},
    }
    a = assemble_packet(episode=ep, bars=bars)
    b = assemble_packet(episode=ep, bars=bars)
    assert packet_hash(a) == packet_hash(b)
    assert a["boundary_motion"]["descriptive_labels_are_not_gates"] is True
    assert a["local_structure"]["not_a_direction_classifier"] is True
    assert a["market_synchrony"]["burst_count_is_index_not_invalidity_threshold"] is True
    assert a["relative_strength"]["beta_adjusted_residual_status"] == "NOT_IN_MP1"


def test_build_outcome_independent_of_pre_t0_mutation():
    bars, t0 = _walk_long(future_reclaim=True)
    sig = {
        "entry_price": 90.0, "mae_pct": 0.01, "mfe_pct": 0.0,
        "realized_pnl_pct": -0.01, "hit_invalidation_first": True, "data_ok": True,
    }
    o1 = build_outcome(
        episode_id="e", side="LONG", t0=t0, bars=bars, entry_price=90.0,
        h_max_4h=105.0, l_min_4h=95.0, atr=1.5, primary_signal=sig,
    )
    bars[0]["close"] = 1.0
    bars[0]["low"] = 0.5
    o2 = build_outcome(
        episode_id="e", side="LONG", t0=t0, bars=bars, entry_price=90.0,
        h_max_4h=105.0, l_min_4h=95.0, atr=1.5, primary_signal=sig,
    )
    assert o1["premise_path_outcome"] == o2["premise_path_outcome"]
    assert o1["first_midline_hit_at"] == o2["first_midline_hit_at"]
