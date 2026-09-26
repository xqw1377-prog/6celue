"""Strategy Instance - Per-symbol parameter container.

Each symbol gets ONE instance that holds its behavioral parameters.
All instances share the same StrategyTemplate (logic structure).
Parameters evolve via the SPES learning engine.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


@dataclass
class StrategyInstance:
    """Per-symbol parameter instance.

    Shares the same strategy template but with symbol-specific parameters.
    Parameters are the ONLY thing that differs between symbols.
    """

    symbol: str = ""

    # ─── DESE Parameters ───
    dese_k: float = 0.2

    # ─── Risk Parameters ───
    atr_sl: float = 15.0
    max_rr: float = 3.5
    max_hold_bars: int = 960
    cooldown_bars: int = 40

    # ─── Trailing Parameters ───
    trailing_step: float = 0.2

    # ─── State Machine Thresholds ───
    state1_threshold: float = 1.0   # EARLY → TRENDING
    state2_threshold: float = 2.0   # TRENDING → PROTECTED

    # ─── Signal Parameters ───
    omega_low: float = 0.5
    omega_high: float = 5.0
    edge_threshold: float = 0.01
    vol_max: float = 1.0

    # ─── Metadata ───
    cluster: str = "HYBRID"
    version: int = 1
    last_updated: str = ""

    def to_params_dict(self) -> dict[str, Any]:
        """Export as parameter dict (for version_manager compatibility)."""
        return {
            "dese_k": self.dese_k,
            "atr_sl_multiplier": self.atr_sl,
            "max_rr": self.max_rr,
            "max_hold_bars": self.max_hold_bars,
            "cooldown_bars": self.cooldown_bars,
            "trailing_step": self.trailing_step,
            "state1_threshold": self.state1_threshold,
            "state2_threshold": self.state2_threshold,
            "omega_range": [self.omega_low, self.omega_high],
            "edge_threshold": self.edge_threshold,
            "volume_ratio_max": self.vol_max,
            "cluster": self.cluster,
            "version": self.version,
        }

    @classmethod
    def from_params_dict(cls, symbol: str, params: dict[str, Any]) -> "StrategyInstance":
        """Create instance from parameter dict."""
        omega_range = params.get("omega_range", [0.5, 5.0])
        return cls(
            symbol=symbol,
            dese_k=float(params.get("dese_k", 0.2)),
            atr_sl=float(params.get("atr_sl_multiplier", 15.0)),
            max_rr=float(params.get("max_rr", 3.5)),
            max_hold_bars=int(params.get("max_hold_bars", 960)),
            cooldown_bars=int(params.get("cooldown_bars", 40)),
            trailing_step=float(params.get("trailing_step", 0.2)),
            state1_threshold=float(params.get("state1_threshold", 1.0)),
            state2_threshold=float(params.get("state2_threshold", 2.0)),
            omega_low=float(omega_range[0]) if isinstance(omega_range, list) else 0.5,
            omega_high=float(omega_range[1]) if isinstance(omega_range, list) else 5.0,
            edge_threshold=float(params.get("edge_threshold", 0.01)),
            vol_max=float(params.get("volume_ratio_max", 1.0)),
            cluster=str(params.get("cluster", "HYBRID")),
            version=int(params.get("version", 1)),
        )

    def save(self, path: Path | None = None):
        """Save instance to disk."""
        if path is None:
            path = ROOT / "outputs" / "strategy_instances" / f"{self.symbol}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "symbol": self.symbol,
            "params": self.to_params_dict(),
            "updated_at": self.last_updated,
        }
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, symbol: str, path: Path | None = None) -> "StrategyInstance | None":
        """Load instance from disk."""
        if path is None:
            path = ROOT / "outputs" / "strategy_instances" / f"{symbol}.json"
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        params = data.get("params", {})
        inst = cls.from_params_dict(symbol, params)
        inst.last_updated = data.get("updated_at", "")
        return inst


class InstanceRegistry:
    """Registry of all symbol instances.

    Manages the collection of 23 parameter instances,
    all sharing the same StrategyTemplate.
    """

    def __init__(self):
        self.instances: dict[str, StrategyInstance] = {}

    def register(self, instance: StrategyInstance):
        """Register a symbol instance."""
        self.instances[instance.symbol] = instance

    def get(self, symbol: str) -> StrategyInstance | None:
        """Get instance for a symbol."""
        return self.instances.get(symbol.upper())

    def load_all(self):
        """Load all instances from disk."""
        instances_dir = ROOT / "outputs" / "strategy_instances"
        if not instances_dir.exists():
            return
        for p in instances_dir.glob("*.json"):
            try:
                inst = StrategyInstance.load(p.stem.upper(), p)
                if inst:
                    self.register(inst)
            except Exception:
                continue

    def save_all(self):
        """Save all instances to disk."""
        for inst in self.instances.values():
            inst.save()

    def get_all_params(self) -> dict[str, dict[str, Any]]:
        """Get all parameters as dict."""
        return {sym: inst.to_params_dict() for sym, inst in self.instances.items()}

    def summary(self) -> dict[str, Any]:
        """Get summary of all instances."""
        clusters = {}
        for inst in self.instances.values():
            clusters.setdefault(inst.cluster, []).append(inst.symbol)
        return {
            "total": len(self.instances),
            "by_cluster": clusters,
            "params": self.get_all_params(),
        }
