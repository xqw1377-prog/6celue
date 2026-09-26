"""Read-only universe registry (IQTA23-aligned) from run_env — no live writes."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from strategy_research.iqta_maps.contracts import SymbolRole


@dataclass
class UniverseRegistry:
    universe_version: str
    members: list[str]
    by_symbol: dict[str, dict]

    @property
    def n_members(self) -> int:
        return len(self.members)


def load_universe_registry(
    *,
    state_dir: Path | None = None,
    run_env_path: Path | None = None,
) -> UniverseRegistry:
    path = run_env_path
    if path is None and state_dir is not None:
        path = Path(state_dir) / "run_env.json"
    if path is None or not path.exists():
        return UniverseRegistry(universe_version="unknown", members=[], by_symbol={})

    obj = json.loads(path.read_text(encoding="utf-8"))
    symbols = obj.get("symbols") if isinstance(obj, dict) else None
    if not isinstance(symbols, list):
        symbols = []
    members = [str(s).upper() for s in symbols if str(s).strip()]
    param_hash = str(obj.get("param_hash") or "run_env")
    allow_btc = str(obj.get("V5_ALLOW_BTC_TRADING") or "0")

    by_symbol: dict[str, dict] = {}
    for sym in members:
        role = SymbolRole.TRADE.value
        if sym == "BTCUSDT" and allow_btc.strip() in ("0", "false", "False"):
            role = SymbolRole.OBSERVER.value
        by_symbol[sym] = {
            "symbol": sym,
            "role": role,
            "universe_version": param_hash,
        }
    return UniverseRegistry(universe_version=param_hash, members=members, by_symbol=by_symbol)
