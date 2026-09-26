"""MP0 truth: episodes, frozen edge, dual outcomes. No live grant."""
from __future__ import annotations

from engine.mr_premise_shadow.mp0_truth import (
    NOT_EVALUABLE,
    PREMISE_BROKEN,
    PREMISE_MIXED,
    REVERSION_VALID,
    attach_dual_outcomes,
    cluster_portfolio_premise_bursts,
    cluster_symbol_premise_episodes,
    freeze_edge_levels,
    label_premise_path,
    load_mp0_prereg,
    load_mp_program,
    mp0_shadow_status,
)

BAR = 180_000
AS_OF = 1_700_000_000_000


def _bar(close_ms: int, close: float, *, low: float | None = None, high: float | None = None) -> dict:
    return {
        "close_time_ms": close_ms,
        "open": close,
        "high": float(high if high is not None else close),
        "low": float(low if low is not None else close),
        "close": close,
        "volume": 1.0,
    }


def _future(as_of: int, path: list[tuple[float, float, float]]) -> list[dict]:
    rows = [_bar(as_of, 91.0, low=90.5, high=91.2)]
    t = as_of
    for low, close, high in path:
        t += BAR
        rows.append(_bar(t, close, low=low, high=high))
    return rows


def _pad(path: list[tuple[float, float, float]], n: int, last: tuple[float, float, float]) -> list[tuple[float, float, float]]:
    out = list(path)
    while len(out) < n:
        out.append(last)
    return out


def _edge() -> object:
    return freeze_edge_levels(
        side="LONG", as_of_ms=AS_OF, entry_price=91.0,
        h_max_4h=110.0, l_min_4h=90.0, atr=2.0,
    )


def test_mp0_does_not_grant_live():
    prog = load_mp_program()
    cfg = load_mp0_prereg()
    st = mp0_shadow_status()
    assert prog["jq_production_promotion"] == "ENDED"
    assert prog["live"] == "DENIED"
    assert cfg["grants_entry_permission"] is False
    assert cfg["jq0_amendment_1"]["may_train_mp_gates"] is False
    assert st["grants_entry_permission"] is False
    assert st["execution_order_id"] == ""
    assert st["proven"] == "RECONSTRUCTED_FLOW_HAS_NO_STABLE_EARLY_INFORMATION"
    assert st["not_proven"] == "MACRO_STRUCTURE_PHASE_NEVER_HAVE_EARLY_INFORMATION"


def test_repeat_signals_do_not_expand_sample():
    rows = []
    for i in range(8):
        rows.append({"symbol": "ETHUSDT", "side": "LONG", "signal_time": AS_OF + i * BAR, "entry_price": 91.0})
    rows.append({"symbol": "ETHUSDT", "side": "SHORT", "signal_time": AS_OF + 2 * BAR, "entry_price": 109.0})
    rows.append({"symbol": "BTCUSDT", "side": "LONG", "signal_time": AS_OF, "entry_price": 91.0})
    eps = cluster_symbol_premise_episodes(rows)
    eth_long = [e for e in eps if e["symbol"] == "ETHUSDT" and e["side"] == "LONG"]
    assert len(eth_long) == 1
    assert eth_long[0]["n_raw_signals"] == 8
    assert len(eth_long[0]["repeat_signals"]) == 7
    assert len(eps) == 3


def test_gap_starts_new_edge_process():
    gap = int(load_mp0_prereg()["episode_merge_gap_ms"])
    rows = [
        {"symbol": "SOLUSDT", "side": "LONG", "signal_time": AS_OF},
        {"symbol": "SOLUSDT", "side": "LONG", "signal_time": AS_OF + gap + BAR},
    ]
    eps = cluster_symbol_premise_episodes(rows)
    assert len(eps) == 2


def test_long_hits_mid_before_invalidation_is_reversion_valid():
    edge = _edge()
    assert edge.evaluable is True
    assert abs(edge.reversion_target - 100.0) < 1e-9
    n = int(load_mp0_prereg()["horizon_ms"] / BAR)
    path = _pad([(91.0, 92.0, 100.5), (87.0, 88.0, 89.0)], n, (88.0, 88.5, 89.0))
    lab = label_premise_path(_future(AS_OF, path), edge)
    assert lab["premise_path_outcome"] == REVERSION_VALID
    assert lab["t_reversion_target"] is not None
    assert lab["t_invalidation"] is not None
    assert lab["t_reversion_target"] < lab["t_invalidation"]
    assert lab["grants_entry_permission"] is False


def test_long_hits_invalidation_first_is_broken():
    edge = _edge()
    n = int(load_mp0_prereg()["horizon_ms"] / BAR)
    path = _pad([(87.0, 88.0, 89.0), (99.0, 100.2, 101.0)], n, (100.0, 100.0, 100.2))
    lab = label_premise_path(_future(AS_OF, path), edge)
    assert lab["premise_path_outcome"] == PREMISE_BROKEN
    assert lab["t_invalidation"] < lab["t_reversion_target"]


def test_walk_along_lower_band_without_target_is_broken():
    edge = _edge()
    n = int(load_mp0_prereg()["horizon_ms"] / BAR)
    path = _pad([(89.6, 90.1, 91.0)], n, (89.4, 89.8, 90.5))
    lab = label_premise_path(_future(AS_OF, path), edge)
    assert lab["premise_path_outcome"] == PREMISE_BROKEN
    assert lab["expansion_without_target"] is True
    assert lab["t_reversion_target"] is None


def test_native_salvage_cannot_rewrite_premise():
    edge = _edge()
    n = int(load_mp0_prereg()["horizon_ms"] / BAR)
    path = _pad([(87.0, 88.0, 89.0)], n, (99.5, 100.4, 101.0))
    ep = {
        "episode_id": "ETHUSDT|LONG|" + str(AS_OF),
        "symbol": "ETHUSDT",
        "side": "LONG",
        "primary_signal_time": AS_OF,
        "primary_signal": {
            "side": "LONG",
            "entry_price": 91.0,
            "mae_pct": 0.001,
            "mfe_pct": 0.03,
            "realized_pnl_pct": 0.012,
            "hit_invalidation_first": False,
            "data_ok": True,
        },
        "repeat_signals": [{}],
        "n_raw_signals": 4,
    }
    out = attach_dual_outcomes(ep, _future(AS_OF, path), h_max_4h=110.0, l_min_4h=90.0, atr=2.0)
    assert out["premise_path_outcome"] == PREMISE_BROKEN
    assert out["native_strategy_outcome"] == "BENEFICIAL_COUNTER_MR"
    assert out["native_cannot_rewrite_premise"] is True
    assert out["grants_entry_permission"] is False
    assert out["execution_order_id"] == ""


def test_same_bar_both_barriers_is_mixed():
    edge = _edge()
    n = int(load_mp0_prereg()["horizon_ms"] / BAR)
    path = _pad([(87.0, 91.0, 101.0)], n, (91.0, 91.0, 91.0))
    lab = label_premise_path(_future(AS_OF, path), edge)
    assert lab["premise_path_outcome"] == PREMISE_MIXED


def test_missing_band_is_not_evaluable():
    edge = freeze_edge_levels(
        side="LONG", as_of_ms=AS_OF, entry_price=91.0,
        h_max_4h=None, l_min_4h=90.0, atr=2.0,
    )
    assert edge.evaluable is False
    lab = label_premise_path([], edge)
    assert lab["premise_path_outcome"] == NOT_EVALUABLE


def test_portfolio_burst_is_same_side_multi_symbol():
    t0 = AS_OF
    eps = cluster_symbol_premise_episodes([
        {"symbol": "BTCUSDT", "side": "LONG", "signal_time": t0},
        {"symbol": "ETHUSDT", "side": "LONG", "signal_time": t0 + 10 * BAR},
        {"symbol": "SOLUSDT", "side": "LONG", "signal_time": t0 + 20 * BAR},
        {"symbol": "BNBUSDT", "side": "SHORT", "signal_time": t0 + 5 * BAR},
        {"symbol": "AAVEUSDT", "side": "LONG", "signal_time": t0 + 3 * 3_600_000},
    ])
    bursts = cluster_portfolio_premise_bursts(eps)
    long_bursts = [b for b in bursts if b["side"] == "LONG"]
    assert len(long_bursts) == 1
    assert long_bursts[0]["n_symbols"] == 3
    assert long_bursts[0]["grants_entry_permission"] is False
    assert all(b["n_symbols"] >= 2 for b in bursts)


def test_short_is_independent_of_long():
    edge = freeze_edge_levels(
        side="SHORT", as_of_ms=AS_OF, entry_price=109.0,
        h_max_4h=110.0, l_min_4h=90.0, atr=2.0,
    )
    n = int(load_mp0_prereg()["horizon_ms"] / BAR)
    path = _pad([(108.0, 108.5, 113.0)], n, (100.0, 100.0, 100.2))
    lab = label_premise_path(_future(AS_OF, path), edge)
    assert lab["premise_path_outcome"] == PREMISE_BROKEN
