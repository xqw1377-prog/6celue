from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


@dataclass
class PolicyThresholds:
    min_trades: int = 3
    keep_density_r_per_hour: float = 0.05
    keep_expectancy_r: float = 0.10
    disable_density_r_per_hour: float = -0.02
    disable_expectancy_r: float = -0.02
    max_keep_loss_rate: float = 0.45
    reduce_leverage_mult: float = 0.5
    keep_leverage_mult: float = 1.0


def _utc_iso() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _decide_symbol_policy(metrics: dict[str, Any], thresholds: PolicyThresholds) -> dict[str, Any]:
    symbol = str(metrics.get("symbol") or "").upper()
    trade_count = _safe_int(metrics.get("trade_count"))
    density = _safe_float(metrics.get("alpha_density_r_per_hour"))
    expectancy = _safe_float(metrics.get("expectancy_r"))
    loss_rate = _safe_float(metrics.get("loss_rate"))
    alpha_sum_r = _safe_float(metrics.get("alpha_sum_r"))
    reason_codes: list[str] = []

    if trade_count < thresholds.min_trades:
        if alpha_sum_r < 0.0:
            action = "DISABLE"
            reason_codes.append("NEGATIVE_ALPHA_LOW_SAMPLE")
            leverage_mult = 0.0
        else:
            action = "REDUCE"
            reason_codes.append("INSUFFICIENT_SAMPLES")
            leverage_mult = thresholds.reduce_leverage_mult
    elif (
        density >= thresholds.keep_density_r_per_hour
        and expectancy >= thresholds.keep_expectancy_r
        and loss_rate <= thresholds.max_keep_loss_rate
    ):
        action = "KEEP"
        reason_codes.append("POSITIVE_DENSITY")
        leverage_mult = thresholds.keep_leverage_mult
    elif density <= thresholds.disable_density_r_per_hour or expectancy <= thresholds.disable_expectancy_r:
        action = "DISABLE"
        if density <= thresholds.disable_density_r_per_hour:
            reason_codes.append("NEGATIVE_DENSITY")
        if expectancy <= thresholds.disable_expectancy_r:
            reason_codes.append("NEGATIVE_EXPECTANCY")
        leverage_mult = 0.0
    else:
        action = "REDUCE"
        reason_codes.append("MID_ALPHA")
        if loss_rate > thresholds.max_keep_loss_rate:
            reason_codes.append("HIGH_LOSS_RATE")
        leverage_mult = thresholds.reduce_leverage_mult

    return {
        "symbol": symbol,
        "action": action,
        "trading_enabled": action != "DISABLE",
        "leverage_mult": leverage_mult,
        "reason_codes": reason_codes,
        "metrics": {
            "trade_count": trade_count,
            "alpha_sum_r": round(alpha_sum_r, 6),
            "alpha_density_r_per_hour": round(density, 6),
            "expectancy_r": round(expectancy, 6),
            "loss_rate": round(loss_rate, 6),
            "shadow_count": _safe_int(metrics.get("shadow_count")),
            "active_hours": round(_safe_float(metrics.get("active_hours")), 4),
            "hermes_exit_count": _safe_int(metrics.get("hermes_exit_count")),
        },
    }


def build_symbol_policy_payload(
    symbol_metrics: dict[str, dict[str, Any]],
    *,
    thresholds: PolicyThresholds | None = None,
    source: str = "",
    scope: str = "alpha_density_engine_v1",
) -> dict[str, Any]:
    cfg = thresholds or PolicyThresholds()
    items = {
        symbol: _decide_symbol_policy(metrics, cfg)
        for symbol, metrics in sorted(symbol_metrics.items(), key=lambda item: item[0])
    }
    enabled = sorted([symbol for symbol, row in items.items() if bool(row.get("trading_enabled"))])
    disabled = sorted([symbol for symbol, row in items.items() if not bool(row.get("trading_enabled"))])
    reduced = sorted([symbol for symbol, row in items.items() if str(row.get("action") or "") == "REDUCE"])
    return {
        "generated_at_utc": _utc_iso(),
        "scope": scope,
        "source": source,
        "summary": {
            "symbol_count": len(items),
            "enabled_count": len(enabled),
            "disabled_count": len(disabled),
            "reduced_count": len(reduced),
        },
        "thresholds": {
            "min_trades": cfg.min_trades,
            "keep_density_r_per_hour": cfg.keep_density_r_per_hour,
            "keep_expectancy_r": cfg.keep_expectancy_r,
            "disable_density_r_per_hour": cfg.disable_density_r_per_hour,
            "disable_expectancy_r": cfg.disable_expectancy_r,
            "max_keep_loss_rate": cfg.max_keep_loss_rate,
        },
        "enabled_symbols": enabled,
        "disabled_symbols": disabled,
        "reduced_symbols": reduced,
        "symbols": items,
    }
