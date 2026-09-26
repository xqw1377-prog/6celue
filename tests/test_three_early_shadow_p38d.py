"""P3.8D three-layer contract: overlap, min core, notional is execution."""
from __future__ import annotations

from engine.three_early_shadow.p38d_eligibility import (
    EXECUTION_NOT_EVALUATED,
    MIN_CORE_MEMBERS,
    evidence_from_layers,
)


def test_min_core_is_two_not_all_three():
    assert MIN_CORE_MEMBERS == 2
    layers = {
        "ETHUSDT": {"data": {"available": True}},
        "SOLUSDT": {"data": {"available": True}},
        "BNBUSDT": {"data": {"available": False}},
        "BTCUSDT": {"data": {"available": True}},
        "XRPUSDT": {"data": {"available": True}},
        "DOGEUSDT": {"data": {"available": True}},
    }
    ev = evidence_from_layers(layers)
    assert ev["core_confirmation_pool_complete"] is True
    assert "BNBUSDT" not in ev["core_available"]
    assert "ETHUSDT" in ev["breadth_members"]
    assert "BTCUSDT" not in ev["breadth_members"]


def test_execution_book_never_evaluated():
    assert EXECUTION_NOT_EVALUATED == "EXECUTION_NOT_EVALUATED"


def test_one_core_fail_does_not_pass():
    layers = {
        "ETHUSDT": {"data": {"available": True}},
        "SOLUSDT": {"data": {"available": False}},
        "BNBUSDT": {"data": {"available": False}},
        "BTCUSDT": {"data": {"available": True}},
    }
    ev = evidence_from_layers(layers)
    assert ev["core_confirmation_pool_complete"] is False
