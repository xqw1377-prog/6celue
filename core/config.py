from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = _deep_merge(result[k], v)  # type: ignore[arg-type]
        else:
            result[k] = v
    return result


def _env_bool(name: str) -> bool | None:
    v = os.environ.get(name)
    if v is None:
        return None
    if v.strip().lower() in ("1", "true", "yes", "y", "on"):
        return True
    if v.strip().lower() in ("0", "false", "no", "n", "off"):
        return False
    return None


def _env_int(name: str) -> int | None:
    v = os.environ.get(name)
    if v is None or not v.strip():
        return None
    try:
        return int(v)
    except ValueError:
        return None


def _env_float(name: str) -> float | None:
    v = os.environ.get(name)
    if v is None or not v.strip():
        return None
    try:
        return float(v)
    except ValueError:
        return None


def load_settings(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if path.exists():
        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        if isinstance(raw, dict):
            data = raw

    env_override: dict[str, Any] = {}

    testnet = _env_bool("BINANCE_TESTNET")
    if testnet is not None:
        env_override = _deep_merge(env_override, {"exchange": {"testnet": testnet}})

    leverage = _env_int("LEVERAGE")
    if leverage is not None:
        env_override = _deep_merge(env_override, {"exchange": {"leverage": leverage}})

    heartbeat = _env_float("HEARTBEAT_INTERVAL_S")
    if heartbeat is not None:
        env_override = _deep_merge(env_override, {"trading": {"heartbeat_interval_s": heartbeat}})

    kline_interval = os.environ.get("KLINE_INTERVAL")
    if kline_interval:
        env_override = _deep_merge(env_override, {"trading": {"kline_interval": kline_interval}})

    min_bars = _env_int("MIN_BARS_BEFORE_TRADING")
    if min_bars is not None:
        env_override = _deep_merge(env_override, {"trading": {"min_bars_before_trading": min_bars}})

    return _deep_merge(data, env_override)


@dataclass(frozen=True)
class TradingSettings:
    symbols: list[str]
    testnet: bool
    leverage: int
    kline_interval: str
    heartbeat_interval_s: float
    min_bars_before_trading: int
    history_klines_limit: int
    risk_per_trade_pct: float
    max_trade_pct: float
    max_margin_ratio: float
    max_daily_loss_usd: float
    balance_sync_fail_threshold: int


def parse_trading_settings(raw: dict[str, Any]) -> TradingSettings:
    symbols = raw.get("symbols") or []
    if not isinstance(symbols, list):
        symbols = []

    exchange = raw.get("exchange") if isinstance(raw.get("exchange"), dict) else {}
    trading = raw.get("trading") if isinstance(raw.get("trading"), dict) else {}
    risk = raw.get("risk") if isinstance(raw.get("risk"), dict) else {}
    guards = raw.get("guards") if isinstance(raw.get("guards"), dict) else {}

    return TradingSettings(
        symbols=[str(s) for s in symbols],
        testnet=bool(exchange.get("testnet", False)),
        leverage=int(exchange.get("leverage", 30)),
        kline_interval=str(trading.get("kline_interval", "3m")),
        heartbeat_interval_s=float(trading.get("heartbeat_interval_s", 30.0)),
        min_bars_before_trading=int(trading.get("min_bars_before_trading", 100)),
        history_klines_limit=int(trading.get("history_klines_limit", 500)),
        risk_per_trade_pct=float(risk.get("risk_per_trade_pct", 0.015)),
        max_trade_pct=float(risk.get("max_trade_pct", 0.25)),
        max_margin_ratio=float(risk.get("max_margin_ratio", 0.8)),
        max_daily_loss_usd=float(risk.get("max_daily_loss_usd", 0.0)),
        balance_sync_fail_threshold=int(guards.get("balance_sync_fail_threshold", 3)),
    )
