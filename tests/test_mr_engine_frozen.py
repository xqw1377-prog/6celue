"""4H MR reversal kernel must stay intact under DecisionEngine v2."""
from __future__ import annotations

import inspect

from engine.trader import V4LiveTrader


def test_mr_signal_and_confirm_kernel_still_present():
    assert callable(V4LiveTrader._check_signal)
    assert callable(V4LiveTrader._confirm_supervise)
    assert callable(V4LiveTrader._arm_pending)
    assert callable(V4LiveTrader._mr_open_permitted)


def test_mr_signal_body_is_not_decision_engine():
    src = inspect.getsource(V4LiveTrader._check_signal)
    assert "TREND_LOW" not in src
    assert "DecisionEngine" not in src
    assert "TREND_SWITCH_CLOSING" not in src
    assert "close_barrier" not in src


def test_mr_signal_id_formula_unchanged():
    src = inspect.getsource(V4LiveTrader._make_pending_signal_id)
    assert "signal_id" in src or "sid" in src
    assert "DecisionEngine" not in src


def test_mr_cluster_module_still_loads():
    import engine.live.mr_cluster as mc
    import engine.live.open_quality as oq

    assert callable(mc.evaluate_mr_cluster)
    assert callable(oq.evaluate_open_quality)
