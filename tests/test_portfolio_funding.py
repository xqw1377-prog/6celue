"""Portfolio gates and funding fee unit tests."""

from __future__ import annotations

import os

import pytest

from engine.funding_fee import funding_enabled, funding_interval_bars, funding_rate_8h
from engine.portfolio_gates import PortfolioOpenGate, tier_allowed


def test_tier_allowed_sab():
    assert tier_allowed("S", "SAB")
    assert tier_allowed("A", "SAB")
    assert tier_allowed("B", "SAB")
    assert not tier_allowed("C", "SAB")


def test_portfolio_gate_max_total():
    g = PortfolioOpenGate(max_total=2, max_same_direction=2, allow_tiers="SAB")
    g.register_open("BTCUSDT", "LONG")
    g.register_open("ETHUSDT", "SHORT")
    ok, reason = g.can_open("SOLUSDT", "LONG", "A")
    assert not ok
    assert reason == "MaxTotalPositions"


def test_portfolio_gate_max_same_direction():
    g = PortfolioOpenGate(max_total=7, max_same_direction=2, allow_tiers="SAB")
    g.register_open("AUSDT", "LONG")
    g.register_open("BUSDT", "LONG")
    ok, reason = g.can_open("CUSDT", "LONG", "S")
    assert not ok
    assert reason == "MaxSameDirection"


def test_portfolio_gate_tier_reject():
    g = PortfolioOpenGate(max_total=7, max_same_direction=4, allow_tiers="SA")
    ok, reason = g.can_open("XUSDT", "SHORT", "B")
    assert not ok
    assert reason == "TierGate"


def test_funding_fee_env_defaults(monkeypatch):
    monkeypatch.delenv("V5_BACKTEST_FUNDING_ENABLE", raising=False)
    monkeypatch.delenv("V5_BACKTEST_FUNDING_RATE_8H", raising=False)
    assert funding_enabled() is True
    assert funding_rate_8h() == pytest.approx(0.0001)
    assert funding_interval_bars() == 160
