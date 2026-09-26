"""Strategy Factory - Version management for per-coin strategies.

Each coin has an immutable strategy_vN.json. The factory:
- Loads the current version for a coin
- Creates new versions from refit results
- Supports rollback to previous versions
- Ensures execution engine only reads frozen versions
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
VERSIONS_DIR = ROOT / "outputs" / "strategy_versions"
LIVE_DIR = ROOT / "state_live"


def _version_path(symbol: str, version: int) -> Path:
    coin = symbol.upper().replace("USDT", "")
    return VERSIONS_DIR / f"{coin}_v{version}.json"


def _latest_version(symbol: str) -> int:
    coin = symbol.upper().replace("USDT", "")
    versions = sorted(VERSIONS_DIR.glob(f"{coin}_v*.json"))
    if not versions:
        return 0
    try:
        return max(int(p.stem.split("_v")[1]) for p in versions if "_v" in p.stem)
    except (ValueError, IndexError):
        return 0


def get_current(symbol: str) -> dict[str, Any] | None:
    """Get the current frozen strategy for a coin."""
    coin = symbol.upper().replace("USDT", "")
    v = _latest_version(symbol)
    if v <= 0:
        return None
    p = _version_path(symbol, v)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def create_version(
    symbol: str,
    params: dict[str, Any],
    *,
    source: str = "refit",
    metrics: dict[str, Any] | None = None,
    base_version: int = 0,
) -> int:
    """Create a new immutable strategy version.

    Args:
        symbol: e.g. "SOLUSDT"
        params: strategy parameters (omega, edge, atr_sl, trail, etc.)
        source: "refit" | "daily_adjust" | "manual"
        metrics: backtest metrics that justified this version
        base_version: version this was derived from (0 = fresh)

    Returns:
        new version number
    """
    coin = symbol.upper().replace("USDT", "")
    new_v = _latest_version(symbol) + 1

    payload = {
        "schema_version": "1.0",
        "symbol": symbol.upper(),
        "coin": coin,
        "version": new_v,
        "base_version": base_version,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "source": source,
        "params": params,
        "metrics": metrics or {},
        "immutable": True,
    }

    p = _version_path(symbol, new_v)
    p.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return new_v


def rollback(symbol: str, to_version: int) -> bool:
    """Rollback to a previous version by creating a new version copy."""
    coin = symbol.upper().replace("USDT", "")
    src = _version_path(symbol, to_version)
    if not src.exists():
        return False
    old = json.loads(src.read_text(encoding="utf-8"))
    new_v = create_version(
        symbol,
        old["params"],
        source=f"rollback_v{to_version}",
        metrics=old.get("metrics"),
        base_version=to_version,
    )
    return new_v > 0


def list_versions(symbol: str) -> list[dict[str, Any]]:
    """List all versions for a coin."""
    coin = symbol.upper().replace("USDT", "")
    versions = []
    for p in sorted(VERSIONS_DIR.glob(f"{coin}_v*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            versions.append({
                "version": d.get("version", 0),
                "source": d.get("source", ""),
                "created": d.get("created_at_utc", ""),
                "params_keys": list(d.get("params", {}).keys()),
            })
        except Exception:
            continue
    return versions


def diff_versions(symbol: str, v1: int, v2: int) -> dict[str, Any]:
    """Show parameter differences between two versions."""
    p1 = _version_path(symbol, v1)
    p2 = _version_path(symbol, v2)
    if not p1.exists() or not p2.exists():
        return {"error": "version not found"}
    d1 = json.loads(p1.read_text(encoding="utf-8"))
    d2 = json.loads(p2.read_text(encoding="utf-8"))
    params1 = d1.get("params", {})
    params2 = d2.get("params", {})
    all_keys = sorted(set(list(params1.keys()) + list(params2.keys())))
    diff = {}
    for k in all_keys:
        val1 = params1.get(k)
        val2 = params2.get(k)
        if val1 != val2:
            diff[k] = {"v1": val1, "v2": val2}
    return diff


def get_dese_threshold(symbol: str) -> float:
    """Get DESE threshold for a coin from its current strategy version."""
    current = get_current(symbol)
    if current and "params" in current:
        return float(current["params"].get("dese_threshold", 0.2))
    from engine.dese import get_threshold
    return get_threshold(symbol)
