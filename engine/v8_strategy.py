from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


V8_MOTHER_NAME = "V8"
V8_MOTHER_SCHEMA_VERSION = "1.0"


@dataclass(frozen=True)
class V8MotherDefinition:
    mother_name: str = V8_MOTHER_NAME
    mother_schema_version: str = V8_MOTHER_SCHEMA_VERSION
    framework_scope: str = "shared_strategy_framework"
    per_coin_data_in_scope: bool = False
    capital_allocation_in_mother: bool = False
    execution_only_outside_mother: bool = True
    core_layers: list[str] = field(default_factory=lambda: [
        "signal_framework",
        "entry_framework",
        "exit_framework",
        "btc_context_framework",
    ])
    replay_parity_layers: list[str] = field(default_factory=lambda: [
        "tier_gate",
        "trend_gate",
        "btc_master_gate",
        "btc_burst_gate",
        "btc_turnover_exhaustion",
        "direction_lock",
        "direction_fuse",
        "alpha_override",
        "zero_liquidation",
        "regime_conservative_overlay",
    ])
    excluded_layers: list[str] = field(default_factory=lambda: [
        "capital_allocation",
        "wallet_budgeting",
        "margin_allocator",
        "exchange_order_safety",
        "position_reconcile",
        "protective_order_restore",
    ])
    parameter_slots: list[str] = field(default_factory=lambda: [
        "signal.omega_range",
        "signal.edge_threshold",
        "signal.volume_ratio_max",
        "signal.kappa_direction_filter",
        "signal.adx_filter",
        "signal.adx_threshold",
        "exit_rules.atr_sl_multiplier",
        "exit_rules.atr_period",
        "exit_rules.trailing_step",
        "exit_rules.max_rr",
        "exit_rules.cooldown_bars",
        "exit_rules.confirm_bars",
        "exit_rules.max_hold_bars",
        "exit_rules.risk_pct",
        "vpe_profile.*",
        "offline_env.*",
    ])


@dataclass(frozen=True)
class V8PackMeta:
    mother_name: str = V8_MOTHER_NAME
    mother_schema_version: str = V8_MOTHER_SCHEMA_VERSION
    framework_scope: str = "shared_strategy_framework"
    replay_parity_enabled: bool = True
    capital_allocation_in_mother: bool = False


def get_v8_mother_definition() -> V8MotherDefinition:
    return V8MotherDefinition()


def get_v8_pack_meta() -> V8PackMeta:
    return V8PackMeta()


def get_v8_mother_definition_dict() -> dict[str, Any]:
    return asdict(get_v8_mother_definition())


def get_v8_pack_meta_dict() -> dict[str, Any]:
    return asdict(get_v8_pack_meta())
