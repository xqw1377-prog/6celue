"""Strategy path resolution and trader factory."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
from typing import Any

from engine.exception_tracker import EXCEPTION_LOG
from engine.strategy_pack import StrategyPack, read_strategy_pack
from engine.trader import V4LiveTrader

from engine.live.constants import ROOT

logger = logging.getLogger(__name__)

def _load_strategy_paths(state_dir: Path) -> dict[str, str]:
    allow_state_strategy_paths = str(os.environ.get("V5_ALLOW_STATE_STRATEGY_PATHS", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
    if not allow_state_strategy_paths:
        logger.warning("[StrategyPaths] Ignoring state strategy_paths.json; using config/strategies/*_golden.json")
        return {}
    p = state_dir / "strategy_paths.json"
    if not p.exists():
        return {}
    try:
        from engine.json_io import load_json

        raw = load_json(p)
        if isinstance(raw, dict) and isinstance(raw.get("paths"), dict):
            raw = raw.get("paths") or {}
        if not isinstance(raw, dict):
            return {}
        out: dict[str, str] = {}
        for k, v in raw.items():
            if not k or not v:
                continue
            out[str(k).upper().strip()] = str(v).strip()
        return out
    except Exception:
        return {}


_STRATEGY_PATHS_CACHE: dict[str, Any] = {"mtime": 0.0, "paths": {}}


def _get_strategy_paths_cached(state_dir: Path) -> dict[str, str]:
    try:
        allow_state_strategy_paths = str(os.environ.get("V5_ALLOW_STATE_STRATEGY_PATHS", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
    except Exception:
        allow_state_strategy_paths = False
    if not allow_state_strategy_paths:
        return {}
    p = state_dir / "strategy_paths.json"
    try:
        mt = float(p.stat().st_mtime) if p.exists() else 0.0
    except Exception:
        mt = 0.0
    if mt <= 0:
        return {}
    cache_mt = float(_STRATEGY_PATHS_CACHE.get("mtime") or 0.0)
    if mt > cache_mt + 1e-6:
        _STRATEGY_PATHS_CACHE["paths"] = _load_strategy_paths(state_dir)
        _STRATEGY_PATHS_CACHE["mtime"] = mt
    out = _STRATEGY_PATHS_CACHE.get("paths") or {}
    return dict(out) if isinstance(out, dict) else {}


def _append_jsonl(path: Path, obj: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")
            f.flush()
    except Exception as _e:
        EXCEPTION_LOG.record("main.append_jsonl", _e)


def build_v5_trader(coin: str, *, symbol: str = "", strategy_paths: dict[str, str] | None = None) -> V4LiveTrader:
    """Build a V4LiveTrader (V5 logic) from config for a specific coin."""
    config_dir = ROOT / "config" / "strategies"
    config_path: Path = config_dir / f"{coin.lower()}02_golden.json"
    sp = strategy_paths or {}
    if symbol:
        k = str(symbol).upper().strip()
        if k in sp:
            p = Path(str(sp[k]))
            if not p.is_absolute():
                p = ROOT / p
            config_path = p
    if coin:
        k = str(coin).upper().strip()
        if k in sp:
            p = Path(str(sp[k]))
            if not p.is_absolute():
                p = ROOT / p
            config_path = p

    if not config_path.exists():
        raise FileNotFoundError(f"V5 config not found: {config_path}")

    raw = config_path.read_bytes()
    trader = V4LiveTrader.from_config(str(config_path), coin=coin)
    try:
        trader.audit_source = "live"
    except Exception:
        setattr(trader, "audit_source", "live")
    try:
        setattr(trader, "_config_path", str(config_path))
        setattr(trader, "_config_sha1", hashlib.sha1(raw).hexdigest())
    except Exception as _e:
        EXCEPTION_LOG.record("main.build_trader_sha1", _e)
    return trader


def load_strategy_pack_for_live() -> StrategyPack | None:
    pack_path = str(os.environ.get("V5_STRATEGY_PACK_PATH", "") or "").strip()
    if not pack_path:
        try:
            state_dir = str(os.environ.get("V5_STATE_DIR", "") or "").strip()
            if state_dir:
                candidate = Path(state_dir) / "strategy_pack.json"
                if candidate.exists():
                    pack_path = str(candidate)
        except Exception as _e:
            EXCEPTION_LOG.record("main.load_strategy_pack_candidate", _e)
    if not pack_path:
        try:
            candidate = (ROOT / "state_live" / "strategy_pack.json")
            if candidate.exists():
                pack_path = str(candidate)
        except Exception as _e:
            EXCEPTION_LOG.record("main.load_strategy_pack_candidate_2", _e)
    if not pack_path:
        return None
    try:
        return read_strategy_pack(pack_path)
    except Exception as e:
        logger.warning("[StrategyPack] Failed to read %s: %s", pack_path, e)
        return None
