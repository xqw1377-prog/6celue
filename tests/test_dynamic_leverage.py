"""Dynamic per-open leverage (S/A/B), not a hard 8x cap."""

from __future__ import annotations

from engine.live.helpers import (
    leverage_meets_open_min,
    open_min_leverage,
    resolve_open_leverage,
    resolve_signal_tier,
)


def test_tier_leverage_table(monkeypatch):
    monkeypatch.setenv("V5_LEVERAGE_TIER_S", "30")
    monkeypatch.setenv("V5_LEVERAGE_TIER_A", "20")
    monkeypatch.setenv("V5_LEVERAGE_TIER_B", "15")
    monkeypatch.setenv("V5_LEVERAGE_MAX", "50")
    assert resolve_open_leverage("S") == 30
    assert resolve_open_leverage("A") == 20
    assert resolve_open_leverage("B") == 15


def test_omega_promotes_tier(monkeypatch):
    monkeypatch.setenv("SIGNAL_TIER_S_OMEGA", "3.5")
    monkeypatch.setenv("SIGNAL_TIER_A_OMEGA", "2.0")
    monkeypatch.setenv("V5_LEVERAGE_TIER_S", "30")
    monkeypatch.setenv("V5_LEVERAGE_TIER_A", "20")
    monkeypatch.setenv("V5_LEVERAGE_TIER_B", "15")
    assert resolve_signal_tier(3.6) == "S"
    assert resolve_signal_tier(2.2) == "A"
    assert resolve_signal_tier(1.6) == "B"
    assert resolve_open_leverage("", omega=3.6) == 30
    assert resolve_open_leverage("", omega=2.2) == 20


def test_explicit_leverage_wins_but_respects_cap(monkeypatch):
    monkeypatch.setenv("V5_LEVERAGE_MAX", "50")
    assert resolve_open_leverage("B", explicit=40) == 40
    assert resolve_open_leverage("S", explicit=80) == 50


def test_open_min_leverage_default_is_ten(monkeypatch):
    monkeypatch.delenv("V5_OPEN_MIN_LEVERAGE", raising=False)
    assert open_min_leverage() == 10
    ok, why = leverage_meets_open_min(10)
    assert ok and why == "OK"
    ok9, why9 = leverage_meets_open_min(9)
    assert not ok9
    assert why9 == "LeverageBelowMin(9<10)"
    ok5, why5 = leverage_meets_open_min(5)
    assert not ok5
    assert why5 == "LeverageBelowMin(5<10)"


def test_open_min_leverage_never_bumps(monkeypatch):
    monkeypatch.setenv("V5_OPEN_MIN_LEVERAGE", "10")
    monkeypatch.setenv("V5_LEVERAGE_MAX", "50")
    monkeypatch.setenv("V5_LEVERAGE_TIER_B", "8")
    assert resolve_open_leverage("B") == 8
    ok, why = leverage_meets_open_min(8)
    assert not ok
    assert "LeverageBelowMin" in why


def test_open_min_leverage_zero_disables(monkeypatch):
    monkeypatch.setenv("V5_OPEN_MIN_LEVERAGE", "0")
    ok, why = leverage_meets_open_min(3)
    assert ok and why == "OK"


def test_agent_aborts_below_min_leverage_without_bump():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "engine" / "live" / "agent.py").read_text(
        encoding="utf-8"
    )
    assert "_abort_if_leverage_below_min" in src
    assert "LeverageBelowMin" in src or "leverage_meets_open_min" in src
    assert 'where="pre_set_leverage"' in src
    assert 'where="post_calibrate"' in src
    assert "do not bump leverage" in src


def test_abort_if_leverage_below_min_skips_without_bump(monkeypatch):
    from pathlib import Path
    from unittest.mock import MagicMock

    from engine.live.agent import V5TradingAgent
    from engine.trader import V4LiveTrader

    monkeypatch.setenv("V5_OPEN_MIN_LEVERAGE", "10")
    root = Path(__file__).resolve().parents[1]
    trader = V4LiveTrader.from_config(str(root / "config" / "strategies" / "ena02_golden.json"), coin="ENA")
    agent = V5TradingAgent("ENAUSDT", trader, MagicMock(), dry_run=True, leverage=15)
    agent.leverage = 7
    agent._record_open_signal = MagicMock()
    agent._record_execution_event = MagicMock()
    agent.trader.abort_open = MagicMock()
    evt = MagicMock()
    assert agent._abort_if_leverage_below_min(evt, "SHORT", where="pre_set_leverage") is True
    assert agent.leverage == 7
    agent.trader.abort_open.assert_called_once()
    agent._record_open_signal.assert_called_once()
    reason = agent._record_open_signal.call_args[0][2]
    assert reason == "LeverageBelowMin(7<10)"

    agent.leverage = 10
    assert agent._abort_if_leverage_below_min(evt, "SHORT", where="pre_set_leverage") is False
    assert agent.leverage == 10


def test_agent_no_longer_caps_init_leverage_at_default():
    from pathlib import Path
    from unittest.mock import MagicMock

    from engine.live.agent import V5TradingAgent
    from engine.trader import V4LiveTrader

    root = Path(__file__).resolve().parents[1]
    trader = V4LiveTrader.from_config(str(root / "config" / "strategies" / "ena02_golden.json"), coin="ENA")
    agent = V5TradingAgent("ENAUSDT", trader, MagicMock(), dry_run=True, leverage=30)
    assert agent.leverage == 30
    assert agent._configured_leverage == 30
