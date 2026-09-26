"""MP1R: univariate / earliness / stability. No score, no gate, no live."""
from __future__ import annotations

import inspect

import numpy as np

from engine.mr_premise_shadow.mp1_corpus import load_mp1r_prereg
from engine.mr_premise_shadow.mp1_diagnose import (
    FORBIDDEN_OUTPUT,
    apply_go,
    cliffs_delta,
    domain_verdicts,
    flatten_numeric,
    observe_at,
    univariate_numeric,
)


def test_prereg_forbids_search_and_live():
    r = load_mp1r_prereg()
    assert r["status"] == "NOT-STARTED"
    assert r["threshold_search"] is False
    assert r["combination_search"] is False
    assert r["machine_learning"] is False
    assert r["score"] is False
    assert r["live"] == "DENIED"
    assert r["otherwise"]["mp2"] == "STOP"
    assert r["on_go"]["implement_abc_gate"] is False
    assert r["forbid_post_t0_as_early_evidence"] is True


def test_cliffs_delta_complete_and_null():
    a = np.arange(40, dtype=float)
    b = np.arange(40, 80, dtype=float)
    d = cliffs_delta(a, b)
    assert d is not None and d < -0.9
    same = cliffs_delta(a, a)
    assert same is not None and abs(same) < 0.05
    tiny = cliffs_delta(np.array([1.0]), np.array([2.0, 3.0]))
    assert tiny is None


def test_univariate_does_not_search_cutoff():
    cfg = load_mp1r_prereg()
    broken = list(range(40))
    valid = list(range(80, 120))
    row = univariate_numeric(broken, valid, hypo=-1, cfg=cfg)
    assert "cutoff" not in row
    assert "threshold" not in row
    assert row["cliffs_delta"] is not None
    assert row["direction_matches_hypothesis"] is True


def test_flatten_missing_stays_none():
    ev = {
        "side": "LONG",
        "premise_direction_sign": 1,
        "boundary_motion": {"direction_normalized": {}},
        "reclaim": {},
        "local_structure": {},
        "market_synchrony": {},
        "relative_strength": {},
    }
    flat = flatten_numeric(ev)
    assert flat["bm.edge_move_60m_atr"] is None
    assert 0 not in flat.values()


def test_observe_at_rejects_post_t0():
    try:
        observe_at({}, symbol="ETHUSDT", side="LONG", t_obs=10, t0=9, cfg1={"band_lookback_bars": 80, "edge_thr_default": 0.005, "windows_ms": {"15m": 900000, "30m": 1800000, "60m": 3600000}, "descriptive_deadzone_atr": 0.15, "bar_ms": 180000}, burst_size=None)
    except ValueError as e:
        assert "post-t0" in str(e)
    else:
        raise AssertionError("post-t0 must raise")


def test_go_stop_on_overlap():
    cfg = load_mp1r_prereg()
    num = [{
        "id": "bm.edge_move_60m_atr",
        "domain": "boundary_motion",
        "unsigned_diagnostic": False,
        "cliffs_delta": 0.05,
        "direction_matches_hypothesis": True,
        "broken": {"n": 800},
        "valid": {"n": 800},
    }]
    domains = domain_verdicts(num, [], cfg)
    assert domains["boundary_motion"] == "NO STABLE SEPARATION"
    verdict = apply_go(domain=domains, num_table=num, r2={"present_by_t0": [], "present_before_t0": []}, stability={}, cfg=cfg)
    assert verdict["early_premise_information"] == "NO-EVIDENCE"
    assert verdict["mp2"] == "STOP"
    assert verdict["grants_entry_permission"] is False
    assert verdict["live"] == "DENIED"


def test_go_requires_repeatable_and_stability():
    cfg = load_mp1r_prereg()
    row = {
        "id": "sy.same_direction_edge_ratio",
        "domain": "market_synchrony",
        "unsigned_diagnostic": False,
        "cliffs_delta": 0.40,
        "direction_matches_hypothesis": True,
        "broken": {"n": 800, "median": 0.6},
        "valid": {"n": 800, "median": 0.2},
    }
    domains = domain_verdicts([row], [], cfg)
    assert domains["market_synchrony"] == "REPEATABLE"
    weak = {
        "cliffs_delta": 0.20,
        "direction_matches_hypothesis": True,
        "broken": {"n": 400},
        "valid": {"n": 400},
    }
    stab = {
        "sy.same_direction_edge_ratio": {
            "side": {"LONG": dict(weak), "SHORT": dict(weak)},
            "period": {"LOW": dict(weak), "MID": dict(weak), "HIGH": {"cliffs_delta": None}},
            "leave_top_symbol": dict(weak),
        }
    }
    r2 = {"present_by_t0": ["sy.same_direction_edge_ratio"], "present_before_t0": ["sy.same_direction_edge_ratio"]}
    verdict = apply_go(domain=domains, num_table=[row], r2=r2, stability=stab, cfg=cfg)
    assert verdict["go"] is True
    assert verdict["early_premise_information"] == "EVIDENCE"
    assert verdict["mp2"] == "GO"
    assert verdict["implement_abc_gate"] is False


def test_diagnose_module_is_not_live():
    from engine.mr_premise_shadow import mp1_diagnose
    src = inspect.getsource(mp1_diagnose)
    assert "engine.live" not in src
    assert "score" in FORBIDDEN_OUTPUT
    assert "gate" in FORBIDDEN_OUTPUT
