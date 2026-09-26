"""Minimal regression guards for audit P0 fixes."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from engine.json_io import dump_json, load_json, load_json_dict
from engine.trader import EventType

ROOT = Path(__file__).resolve().parents[1]


REQUIRED_EVENT_TYPES = {
    "OPEN_LONG",
    "OPEN_SHORT",
    "CLOSE_STOP",
    "CLOSE_TRAIL",
    "CLOSE_MAX_RR",
    "CLOSE_TIMEOUT",
    "CLOSE_GHOST_GUARD",
    "CLOSE_DRAWDOWN_TP",
    "CLOSE_LOGIC_KILL",
    "CLOSE_TIME_DECAY",
    "CLOSE_HERMES_STOPLOSS",
    "CLOSE_HERMES_TAKEPROFIT",
    "CLOSE_BTC_REVERSAL",
    "CLOSE_BTC_DIR_REVERSAL",
    "REDUCE_BTC_REVERSAL",
    "REDUCE_BTC_DIR_REVERSAL",
    "REDUCE_PRINCIPAL_OUT",
    "TRAIL_UPDATE",
}


def test_event_type_has_required_members():
    names = {e.name for e in EventType}
    missing = REQUIRED_EVENT_TYPES - names
    assert not missing, f"EventType missing: {sorted(missing)}"


def test_agent_and_backtest_eventtype_refs_exist():
    """Static check: EventType.FOO references in agent/backtest must exist on enum."""
    files = [
        ROOT / "engine" / "live" / "agent.py",
        ROOT / "engine" / "backtest.py",
    ]
    missing: list[str] = []
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "EventType"
            ):
                if not hasattr(EventType, node.attr):
                    missing.append(f"{path.name}:{node.lineno}:EventType.{node.attr}")
    assert not missing, "dangling EventType refs:\n" + "\n".join(missing)


def test_close_stop_dispatch_set_constructs():
    """Repro of live close-handler crash: set construction must not AttributeError."""
    close_events = {
        EventType.CLOSE_STOP,
        EventType.CLOSE_GHOST_GUARD,
        EventType.CLOSE_TRAIL,
        EventType.CLOSE_TIMEOUT,
        EventType.CLOSE_DRAWDOWN_TP,
        EventType.CLOSE_BTC_REVERSAL,
        EventType.CLOSE_LOGIC_KILL,
        EventType.CLOSE_HERMES_STOPLOSS,
        EventType.CLOSE_HERMES_TAKEPROFIT,
        EventType.CLOSE_TIME_DECAY,
    }
    assert EventType.CLOSE_STOP in close_events


def test_json_io_strips_multiple_boms(tmp_path: Path):
    payload = {"paths": {"ETHUSDT": "config/strategies/eth02_golden.json"}, "n": 1}
    raw = b"\xef\xbb\xbf\xef\xbb\xbf\xef\xbb\xbf" + (
        b'{"paths":{"ETHUSDT":"config/strategies/eth02_golden.json"},"n":1}'
    )
    p = tmp_path / "triple_bom.json"
    p.write_bytes(raw)
    loaded = load_json(p)
    assert loaded == payload
    assert load_json_dict(p)["n"] == 1


def test_dump_json_writes_without_bom(tmp_path: Path):
    p = tmp_path / "out.json"
    dump_json(p, {"a": 1})
    assert not p.read_bytes().startswith(b"\xef\xbb\xbf")
    assert load_json(p) == {"a": 1}


def test_dashboard_review_scripts_exist():
    for rel in (
        "scripts/hermes_midnight_review.py",
        "scripts/hermes_nightly_trading_review.py",
        "scripts/run_strategy_chain_daily_pipeline.py",
    ):
        assert (ROOT / rel).is_file(), rel


def test_golden_strategies_schema():
    gdir = ROOT / "config" / "strategies"
    goldens = sorted(gdir.glob("*02_golden.json"))
    assert len(goldens) == 24
    for path in goldens:
        cfg = load_json(path)
        assert isinstance(cfg, dict)
        assert "signal" in cfg and "exit_rules" in cfg
        sig = cfg["signal"]
        ex = cfg["exit_rules"]
        assert isinstance(sig.get("omega_range"), list) and len(sig["omega_range"]) == 2
        assert float(sig["omega_range"][0]) < float(sig["omega_range"][1])
        for key in ("edge_threshold", "volume_ratio_max"):
            assert key in sig
        vol_max = float(sig["volume_ratio_max"])
        assert 0.05 <= vol_max < 50.0, f"{path.name} volume_ratio_max={vol_max} looks like a disabled sentinel"
        for key in ("atr_sl_multiplier", "trailing_step", "max_rr", "cooldown_bars", "confirm_bars", "max_hold_bars"):
            assert key in ex


def test_state_live_strategy_paths_readable():
    p = ROOT / "state_live" / "strategy_paths.json"
    if not p.exists():
        pytest.skip("state_live/strategy_paths.json not present")
    data = load_json(p)
    assert isinstance(data, dict)
    paths = data.get("paths") if isinstance(data.get("paths"), dict) else data
    assert isinstance(paths, dict) and len(paths) >= 1
    # No leading BOM after rewrite / tolerant load
    assert isinstance(next(iter(paths.values())), str)


def test_runtime_consistency_allowlist_startup_ok():
    from engine.live.orchestrator import _verify_runtime_consistency

    state_dir = ROOT / "state_live"
    allow_path = state_dir / "open_allow_symbols.json"
    if not allow_path.exists():
        pytest.skip("open_allow_symbols.json not present")
    allow = load_json(allow_path)
    symbols = [str(s).upper() for s in (allow.get("symbols") or [])]
    if not symbols:
        pytest.skip("empty allowlist")
    issues = _verify_runtime_consistency(state_dir, symbols)
    # Allowlist startup must not report missing paths / missing startup membership.
    fatal = [i for i in issues if "not in strategy_paths" in i or "not in startup" in i]
    assert not fatal, fatal


def test_trader_warmup_hooks_exist():
    from engine.trader import Bar, V4LiveTrader

    trader = V4LiveTrader.from_config(str(ROOT / "config" / "strategies" / "ena02_golden.json"), coin="ENA")
    assert callable(getattr(trader, "set_actual_leverage", None))
    assert trader.audit_source == "replay"
    trader.set_actual_leverage(8)
    assert trader.live_leverage == 8
    bar = Bar(timestamp="1700000000000", open=1.0, high=1.1, low=0.9, close=1.05, volume=10.0)
    trader._update_trend_history(bar)
    trader._update_shadow_decision_chain(bar)
    trader.seed_trend_bars_1h([bar])
    assert trader.get_trend_bars_1h()
    assert bar.timestamp_ms == 1700000000000
    assert trader.cooldown == 10


def test_resolve_position_side_hedge_vs_oneway():
    from exchange.binance_client import BinanceClient, PositionModeUnknown

    c = BinanceClient(api_key="x", api_secret="y")
    assert c.try_resolve_position_side("LONG") is None
    try:
        c.resolve_position_side("LONG")
        assert False, "unknown mode must not guess BOTH"
    except PositionModeUnknown:
        pass
    c._hedge_mode = False
    assert c.resolve_position_side("LONG") == "BOTH"
    assert c.resolve_position_side("SHORT") == "BOTH"
    c._hedge_mode = True
    assert c.resolve_position_side("LONG") == "LONG"
    assert c.resolve_position_side("BUY") == "LONG"
    assert c.resolve_position_side("SELL") == "SHORT"


def test_orphan_only_guard_present_in_handle_open():
    src = (ROOT / "engine" / "live" / "agent.py").read_text(encoding="utf-8")
    assert "if self.orphan_only:" in src
    assert "BlockedByRisk:OrphanOnly" in src
    assert "resolve_open_leverage" in src
    assert "min(int(leverage or DEFAULT_LEVERAGE), int(DEFAULT_LEVERAGE))" not in src


def test_sync_trade_position_side_not_close_fill_side():
    """Closing a SHORT is BUY fill — TradeRecord.side must stay SELL (short)."""
    from engine.live.agent import V5TradingAgent

    assert V5TradingAgent._normalize_position_side("SHORT") == "SELL"
    assert V5TradingAgent._normalize_position_side("LONG") == "BUY"
    assert V5TradingAgent._normalize_position_side("BUY") == "BUY"
    assert V5TradingAgent._normalize_position_side("SELL") == "SELL"
    # Infer from close fill only when local side missing
    assert V5TradingAgent._normalize_position_side("", close_side="BUY") == "SELL"
    assert V5TradingAgent._normalize_position_side("", close_side="SELL") == "BUY"
    # Local SHORT must not be overwritten by close BUY
    assert V5TradingAgent._normalize_position_side("SHORT", close_side="BUY") == "SELL"

    src = (ROOT / "engine" / "live" / "agent.py").read_text(encoding="utf-8")
    assert "invalid_for_parity=True" in src
    assert 'invalid_reason=f"sync_trade:{signal_type}"' in src
    assert "_backfill_trade_history_from_exchange" in src
    assert "SYNC_TRADE_INCOMPLETE" in src
    assert "SYNC_TRADE_DROPPED" not in src
    # Regression: must not assign close fill side onto TradeRecord.side
    assert "if close_side in {\"BUY\", \"SELL\"}:\n                    side = close_side" not in src


def test_abort_open_clears_unconfirmed_ghost_position():
    """Rejected opens must not leave internal=OPEN / exchange=NONE ghosts."""
    from engine.trader import OpenPosition, Side, V4LiveTrader

    trader = V4LiveTrader.from_config(str(ROOT / "config" / "strategies" / "ena02_golden.json"), coin="ENA")
    trader._position = OpenPosition(
        side=Side.SHORT,
        entry_bar=10,
        entry_price=1.0,
        entry_price_raw=1.0,
        stop_loss=1.1,
        risk_distance=0.1,
        confirmed=False,
    )
    trader.abort_open()
    assert trader._position is None

    # Confirmed (exchange-backed) position must survive abort_open
    trader._position = OpenPosition(
        side=Side.LONG,
        entry_bar=11,
        entry_price=1.0,
        entry_price_raw=1.0,
        stop_loss=0.9,
        risk_distance=0.1,
        confirmed=True,
    )
    trader.abort_open()
    assert trader._position is not None
    assert trader._position.confirmed is True


def test_heartbeat_skips_fake_trade_for_unconfirmed_desync():
    src = (ROOT / "engine" / "live" / "heartbeat.py").read_text(encoding="utf-8")
    assert "abort unconfirmed desync ghost" in src or "unconfirmed local open" in src
    assert "Unconfirmed opens never hit the exchange" in src

