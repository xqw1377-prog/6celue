from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


@dataclass
class CapitalAllocatorConfig:
    cash_buffer: float = 0.10
    min_weight: float = 0.0
    max_weight: float = 0.25
    boost_mult: float = 1.25
    keep_mult: float = 1.0
    reduce_mult: float = 0.5
    disable_candidate_mult: float = 0.25


def _utc_iso() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return default


def _status_mult(status: str, cfg: CapitalAllocatorConfig) -> float:
    status_u = str(status or "").upper().strip()
    if status_u == "BOOST":
        return cfg.boost_mult
    if status_u == "KEEP":
        return cfg.keep_mult
    if status_u == "REDUCE":
        return cfg.reduce_mult
    if status_u == "DISABLE_CANDIDATE":
        return cfg.disable_candidate_mult
    return 0.0


def _softmax(values: list[float]) -> list[float]:
    if not values:
        return []
    vmax = max(values)
    exps = [math.exp(v - vmax) for v in values]
    total = sum(exps)
    if total <= 0:
        return [1.0 / len(values)] * len(values)
    return [x / total for x in exps]


def build_capital_policy_payload(
    survival_scores: dict[str, Any],
    *,
    source: str = "",
    config: CapitalAllocatorConfig | None = None,
) -> dict[str, Any]:
    cfg = config or CapitalAllocatorConfig()
    symbols = survival_scores.get("symbols") if isinstance(survival_scores.get("symbols"), dict) else {}

    eligible: list[tuple[str, dict[str, Any], float]] = []
    policy_symbols: dict[str, Any] = {}
    for symbol, row in sorted(symbols.items(), key=lambda item: item[0]):
        if not isinstance(row, dict):
            continue
        status = str(row.get("status") or "")
        enabled = bool(row.get("trading_enabled_next", status != "DISABLE"))
        effective_alpha = _safe_float(row.get("effective_alpha"))
        score = max(-5.0, min(5.0, effective_alpha))
        mult = _status_mult(status, cfg)
        if enabled and mult > 0.0:
            eligible.append((symbol, row, score * mult))
        policy_symbols[symbol] = {
            "enabled": enabled,
            "target_weight": 0.0,
            "leverage_mult": round(mult, 6),
            "max_notional_mult": round(mult, 6),
            "capital_action": status,
            "survival_score": _safe_float(row.get("survival_score")),
            "effective_alpha": effective_alpha,
            "reason_codes": list(row.get("reason_codes") or []),
        }

    allocatable = max(0.0, 1.0 - cfg.cash_buffer)
    if eligible:
        probs = _softmax([item[2] for item in eligible])
        for (symbol, row, _scaled_score), prob in zip(eligible, probs):
            target_weight = allocatable * prob
            target_weight = max(cfg.min_weight, min(cfg.max_weight, target_weight))
            policy_symbols[symbol]["target_weight"] = round(target_weight, 6)

    active_symbol_count = sum(1 for row in policy_symbols.values() if bool(row.get("enabled")))
    symbol_weight_sum = round(sum(_safe_float(row.get("target_weight")) for row in policy_symbols.values()), 6)
    cash_weight = round(max(0.0, 1.0 - symbol_weight_sum), 6)
    top_k_weight = round(sum(sorted((_safe_float(row.get("target_weight")) for row in policy_symbols.values()), reverse=True)[:3]), 6)
    payload = {
        "generated_at_utc": _utc_iso(),
        "scope": "spes_v3",
        "source": source,
        "allocator": {
            "method": "softmax_effective_alpha_clamped",
            "min_weight": cfg.min_weight,
            "max_weight": cfg.max_weight,
            "cash_buffer": cfg.cash_buffer,
        },
        "symbols": policy_symbols,
        "portfolio": {
            "active_symbol_count": active_symbol_count,
            "disabled_symbol_count": len(policy_symbols) - active_symbol_count,
            "symbol_weight_sum": symbol_weight_sum,
            "cash_weight": cash_weight,
            "weight_sum": round(symbol_weight_sum + cash_weight, 6),
            "top_k_weight": top_k_weight,
        },
    }
    return payload
