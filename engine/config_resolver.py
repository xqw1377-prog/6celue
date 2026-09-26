"""
Unified runtime configuration resolver.

Precedence (highest wins):
  1. CLI arguments passed into resolve_live_runtime()
  2. Environment variables (.env / process env)
  3. strategy_pack.json (live pack)
  4. config/global_config.json
  5. Code defaults
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from engine.strategy_pack import StrategyPack

ROOT = Path(__file__).resolve().parent.parent
GLOBAL_CONFIG_PATH = ROOT / "config" / "global_config.json"


@dataclass
class LiveRuntimeBootstrap:
    leverage: int = 50
    max_notional_usd: float = 0.0
    risk_usd: float = 20.0
    live_enable_grm: bool = True
    live_grm_notional_cap_usd: float = 0.0
    live_grm_leverage_cap: int = 50
    grm_total_slots: int = 0
    grm_wallet_balance_usd: float = 0.0
    open_allow_tiers: str = ""
    signal_tier_s_omega: float = 0.0
    signal_tier_a_omega: float = 0.0
    sources: dict[str, str] = field(default_factory=dict)


def _env_set(key: str) -> bool:
    raw = os.environ.get(key)
    return raw is not None and str(raw).strip() != ""


def _env_float(key: str, default: float = 0.0) -> float | None:
    if not _env_set(key):
        return None
    try:
        return float(str(os.environ.get(key) or "").strip())
    except (TypeError, ValueError):
        return None


def _env_int(key: str, default: int = 0) -> int | None:
    if not _env_set(key):
        return None
    try:
        return int(float(str(os.environ.get(key) or "").strip()))
    except (TypeError, ValueError):
        return None


def _env_str(key: str) -> str | None:
    if not _env_set(key):
        return None
    return str(os.environ.get(key) or "").strip()


def _env_bool(key: str) -> bool | None:
    raw = _env_str(key)
    if raw is None:
        return None
    return raw.lower() in {"1", "true", "yes", "y", "on"}


def _nested_get(data: dict[str, Any], *keys: str, default: Any = None) -> Any:
    cur: Any = data
    for key in keys:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(key)
    return default if cur is None else cur


def load_global_config(path: Path | None = None) -> dict[str, Any]:
    cfg_path = Path(path or GLOBAL_CONFIG_PATH)
    if not cfg_path.exists():
        return {}
    try:
        with open(cfg_path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _pick(
    name: str,
    *,
    default: Any,
    global_val: Any = None,
    pack_val: Any = None,
    env_val: Any = None,
    cli_val: Any = None,
    cli_explicit: bool = False,
) -> tuple[Any, str]:
    if cli_explicit and cli_val is not None:
        return cli_val, "cli"
    if env_val is not None:
        return env_val, "env"
    if pack_val is not None:
        return pack_val, "strategy_pack"
    if global_val is not None:
        return global_val, "global_config"
    return default, "default"


def resolve_live_runtime(
    *,
    cli_leverage: int,
    cli_max_notional_usd: float,
    cli_risk_usd: float,
    strategy_pack: StrategyPack | None = None,
    symbols: list[str] | None = None,
    max_concurrent_positions: int = 3,
    default_leverage_cap: int = 50,
    global_config: dict[str, Any] | None = None,
    cli_leverage_explicit: bool = False,
    cli_max_notional_explicit: bool = False,
    cli_risk_explicit: bool = False,
) -> LiveRuntimeBootstrap:
    """Resolve live runtime knobs from all configuration layers."""
    gcfg = global_config if global_config is not None else load_global_config()
    sources: dict[str, str] = {}
    out = LiveRuntimeBootstrap()

    pack_enable_grm = bool(getattr(strategy_pack, "enable_grm", True)) if strategy_pack else None
    env_enable_grm = _env_bool("V5_ENABLE_GRM")
    enable_grm, src = _pick(
        "live_enable_grm",
        default=True,
        pack_val=pack_enable_grm,
        env_val=env_enable_grm,
    )
    out.live_enable_grm = bool(enable_grm)
    sources["live_enable_grm"] = src

    g_lev = _nested_get(gcfg, "leverage", "default_leverage")
    pack_lev = int(getattr(strategy_pack, "default_leverage", 0) or 0) if strategy_pack else None
    env_lev = _env_int("LEVERAGE")
    lev, src = _pick(
        "leverage",
        default=int(default_leverage_cap),
        global_val=int(g_lev) if g_lev is not None else None,
        pack_val=pack_lev if pack_lev and pack_lev > 0 else None,
        env_val=env_lev if env_lev and env_lev > 0 else None,
        cli_val=int(cli_leverage or 0) if int(cli_leverage or 0) > 0 else None,
        cli_explicit=cli_leverage_explicit,
    )
    out.leverage = max(1, int(lev or default_leverage_cap))
    sources["leverage"] = src

    g_risk = _nested_get(gcfg, "margin", "risk_usd_per_trade")
    pack_notional = float(getattr(strategy_pack, "max_notional_usd_per_trade", 0) or 0) if strategy_pack else None
    env_notional = _env_float("MAX_NOTIONAL_USD_PER_TRADE")
    env_grm_cap = _env_float("LIVE_GRM_NOTIONAL_CAP_USD")
    if out.live_enable_grm:
        cap = 0.0
        if env_grm_cap is not None and env_grm_cap > 0:
            cap = float(env_grm_cap)
            sources["live_grm_notional_cap_usd"] = "env"
        out.live_grm_notional_cap_usd = cap
        out.max_notional_usd = 0.0
        sources["max_notional_usd"] = "grm_dynamic"
    else:
        notional, src = _pick(
            "max_notional_usd",
            default=0.0,
            global_val=float(_nested_get(gcfg, "margin", "max_notional_usd", default=0) or 0) or None,
            pack_val=pack_notional if pack_notional and pack_notional > 0 else None,
            env_val=env_notional if env_notional is not None else None,
            cli_val=float(cli_max_notional_usd or 0) if float(cli_max_notional_usd or 0) > 0 else None,
            cli_explicit=cli_max_notional_explicit,
        )
        out.max_notional_usd = max(0.0, float(notional or 0.0))
        sources["max_notional_usd"] = src

    env_risk = _env_float("RISK_USD_PER_TRADE")
    risk, src = _pick(
        "risk_usd",
        default=20.0,
        global_val=float(g_risk) if g_risk is not None else None,
        env_val=env_risk if env_risk is not None and env_risk > 0 else None,
        cli_val=float(cli_risk_usd or 0) if float(cli_risk_usd or 0) > 0 else None,
        cli_explicit=cli_risk_explicit,
    )
    out.risk_usd = max(0.0, float(risk or 20.0))
    sources["risk_usd"] = src

    env_grm_lev_cap = _env_int("LIVE_GRM_LEVERAGE_CAP")
    if out.live_enable_grm:
        cap = int(env_grm_lev_cap or 0)
        if cap <= 0:
            cap = 50
            sources["live_grm_leverage_cap"] = "default"
        else:
            sources["live_grm_leverage_cap"] = "env"
        out.live_grm_leverage_cap = cap

    env_slots = _env_int("V5_GRM_TOTAL_SLOTS")
    syms = [str(s).upper().strip() for s in (symbols or []) if str(s).strip()]
    syms = [s for s in syms if s != "BTCUSDT"]
    if env_slots and env_slots > 0:
        slots = int(env_slots)
        sources["grm_total_slots"] = "env"
    elif int(max_concurrent_positions or 0) > 0:
        slots = int(max_concurrent_positions)
        sources["grm_total_slots"] = "max_concurrent_positions"
    else:
        slots = max(1, len(syms) or 24)
        sources["grm_total_slots"] = "symbol_count"
    out.grm_total_slots = int(slots)

    if strategy_pack is not None:
        w0 = float(getattr(strategy_pack, "wallet_balance_usd", 0.0) or 0.0)
        if w0 > 0:
            out.grm_wallet_balance_usd = w0
            sources["grm_wallet_balance_usd"] = "strategy_pack"

    pack_s = float(getattr(strategy_pack, "signal_tier_s_omega", 0.0) or 0.0) if strategy_pack else 0.0
    pack_a = float(getattr(strategy_pack, "signal_tier_a_omega", 0.0) or 0.0) if strategy_pack else 0.0
    env_s = _env_float("SIGNAL_TIER_S_OMEGA")
    env_a = _env_float("SIGNAL_TIER_A_OMEGA")
    out.signal_tier_s_omega, sources["signal_tier_s_omega"] = _pick(
        "signal_tier_s_omega",
        default=0.0,
        pack_val=pack_s if pack_s > 0 else None,
        env_val=env_s if env_s is not None and env_s > 0 else None,
    )
    out.signal_tier_a_omega, sources["signal_tier_a_omega"] = _pick(
        "signal_tier_a_omega",
        default=0.0,
        pack_val=pack_a if pack_a > 0 else None,
        env_val=env_a if env_a is not None and env_a > 0 else None,
    )

    pack_allow = str(getattr(strategy_pack, "allow_tiers", "") or "").strip().upper() if strategy_pack else ""
    env_allow = _env_str("OPEN_ALLOW_TIERS")
    out.open_allow_tiers, sources["open_allow_tiers"] = _pick(
        "open_allow_tiers",
        default="",
        pack_val=pack_allow or None,
        env_val=env_allow.upper() if env_allow else None,
    )

    out.sources = sources
    return out


def apply_live_runtime(bootstrap: LiveRuntimeBootstrap) -> None:
    """Write resolved values back to process environment for legacy readers."""
    os.environ["MAX_NOTIONAL_USD_PER_TRADE"] = str(float(bootstrap.max_notional_usd or 0.0))
    if bootstrap.signal_tier_s_omega > 0:
        os.environ["SIGNAL_TIER_S_OMEGA"] = str(float(bootstrap.signal_tier_s_omega))
    if bootstrap.signal_tier_a_omega > 0:
        os.environ["SIGNAL_TIER_A_OMEGA"] = str(float(bootstrap.signal_tier_a_omega))
    if bootstrap.open_allow_tiers and not _env_set("OPEN_ALLOW_TIERS"):
        os.environ["OPEN_ALLOW_TIERS"] = str(bootstrap.open_allow_tiers)
    if bootstrap.grm_total_slots > 0:
        os.environ["V5_GRM_TOTAL_SLOTS"] = str(int(bootstrap.grm_total_slots))
    if bootstrap.live_enable_grm:
        os.environ["MAX_NOTIONAL_USD_PER_TRADE"] = "0"
