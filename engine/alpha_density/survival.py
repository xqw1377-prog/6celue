from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from statistics import pstdev
from typing import Any


@dataclass
class SurvivalWeights:
    alpha_density: float = 0.4
    stability: float = 0.3
    flip_rate: float = -0.2
    drawdown_penalty: float = -0.1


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


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _normalize_range(value: float, vmin: float, vmax: float) -> float:
    if vmax <= vmin:
        return 0.5
    return _clamp01((value - vmin) / (vmax - vmin))


def _max_drawdown_r(pnl_rs: list[float]) -> float:
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for pnl in pnl_rs:
        equity += float(pnl)
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    return float(max_dd)


def _flip_rate(pnl_rs: list[float]) -> float:
    signs = [1 if x > 0 else -1 if x < 0 else 0 for x in pnl_rs]
    signs = [s for s in signs if s != 0]
    if len(signs) <= 1:
        return 0.0
    flips = sum(1 for idx in range(1, len(signs)) if signs[idx] != signs[idx - 1])
    return float(flips / max(1, len(signs) - 1))


def _dominant_regime_share(trade_rows: list[dict[str, Any]]) -> float:
    counts: dict[str, int] = {}
    for row in trade_rows:
        key = str(row.get("regime") or "UNKNOWN")
        counts[key] = int(counts.get(key, 0)) + 1
    total = sum(counts.values())
    if total <= 0:
        return 0.0
    return max(counts.values()) / float(total)


def _status_from_score(score: float) -> str:
    if score > 0.7:
        return "BOOST"
    if score >= 0.4:
        return "KEEP"
    if score >= 0.2:
        return "REDUCE"
    return "DISABLE"


def _mode_v31_from_score(score: float) -> str:
    if score >= 0.4:
        return "ACTIVE"
    if score >= 0.2:
        return "REDUCED"
    return "OBSERVE"


def _resolve_effective_status(suggested: str, previous_status: str) -> tuple[str, bool, list[str]]:
    prev = str(previous_status or "").upper().strip()
    reasons: list[str] = []
    if suggested == "DISABLE":
        if prev in {"DISABLE_CANDIDATE", "DISABLE"}:
            if prev == "DISABLE":
                return "DISABLE", False, reasons
            reasons.append("SECOND_STRIKE_DISABLE")
            return "DISABLE", True, reasons
        reasons.append("FIRST_STRIKE_DISABLE_CANDIDATE")
        return "DISABLE_CANDIDATE", False, reasons
    if prev == "DISABLE" and suggested in {"BOOST", "KEEP"}:
        reasons.append("RECOVERY_STAGING")
        return "REDUCE", False, reasons
    return suggested, True, reasons


def compute_survival_scores_payload(
    rows: list[dict[str, Any]],
    *,
    previous_payload: dict[str, Any] | None = None,
    source: str = "",
    window: dict[str, Any] | None = None,
    weights: SurvivalWeights | None = None,
) -> dict[str, Any]:
    cfg = weights or SurvivalWeights()
    previous_symbols = {}
    if isinstance(previous_payload, dict):
        previous_symbols = previous_payload.get("symbols") if isinstance(previous_payload.get("symbols"), dict) else {}

    trade_rows_by_symbol: dict[str, list[dict[str, Any]]] = defaultdict(list)
    symbol_shadow_hours: dict[str, float] = {}
    for row in rows:
        symbol = str(row.get("symbol") or "").upper().strip()
        if not symbol:
            continue
        if str(row.get("row_type") or "") == "trade":
            trade_rows_by_symbol[symbol].append(row)

    # Derive active hours from all rows per symbol for stable density.
    ts_by_symbol: dict[str, list[int]] = defaultdict(list)
    for row in rows:
        symbol = str(row.get("symbol") or "").upper().strip()
        ts_ms = _safe_int(row.get("ts_ms"))
        if symbol and ts_ms > 0:
            ts_by_symbol[symbol].append(ts_ms)
    for symbol, ts_vals in ts_by_symbol.items():
        if len(ts_vals) >= 2:
            symbol_shadow_hours[symbol] = max(1.0 / 60.0, (max(ts_vals) - min(ts_vals)) / 1000.0 / 3600.0)
        elif ts_vals:
            symbol_shadow_hours[symbol] = 1.0 / 60.0
        else:
            symbol_shadow_hours[symbol] = 0.0

    pre_metrics: dict[str, dict[str, Any]] = {}
    alpha_density_values: list[float] = []
    effective_alpha_values: list[float] = []
    drawdown_values: list[float] = []
    for symbol, trade_rows in sorted(trade_rows_by_symbol.items(), key=lambda item: item[0]):
        ordered = sorted(trade_rows, key=lambda item: _safe_int(item.get("ts_ms")))
        pnl_rs = [_safe_float(x.get("pnl_r")) for x in ordered]
        active_hours = float(symbol_shadow_hours.get(symbol, 0.0) or 0.0)
        alpha_sum_r = float(sum(pnl_rs))
        alpha_density = alpha_sum_r / active_hours if active_hours > 0 else 0.0
        win_rate = sum(1 for x in pnl_rs if x > 0.0) / float(len(pnl_rs)) if pnl_rs else 0.0
        flip_rate = _flip_rate(pnl_rs)
        drawdown = _max_drawdown_r(pnl_rs)
        gross_profit = sum(x for x in pnl_rs if x > 0.0)
        drawdown_penalty = min(1.0, drawdown / max(1.0, gross_profit)) if drawdown > 0 else 0.0
        volatility = float(pstdev(pnl_rs)) if len(pnl_rs) >= 2 else abs(alpha_sum_r)
        dominant_share = _dominant_regime_share(ordered)
        stability = _clamp01(0.65 * win_rate + 0.35 * dominant_share)
        effective_alpha = alpha_density / max(1.0, volatility * (1.0 + flip_rate))
        alpha_density_values.append(alpha_density)
        effective_alpha_values.append(effective_alpha)
        drawdown_values.append(drawdown_penalty)
        pre_metrics[symbol] = {
            "trade_count": len(pnl_rs),
            "alpha_sum_r": alpha_sum_r,
            "alpha_density_r_per_hour": alpha_density,
            "win_rate": win_rate,
            "flip_rate": flip_rate,
            "max_drawdown_r": drawdown,
            "drawdown_penalty": drawdown_penalty,
            "stability": stability,
            "effective_alpha": effective_alpha,
            "volatility": volatility,
            "active_hours": active_hours,
            "dominant_regime_share": dominant_share,
        }

    dmin = min(alpha_density_values) if alpha_density_values else 0.0
    dmax = max(alpha_density_values) if alpha_density_values else 1.0
    emin = min(effective_alpha_values) if effective_alpha_values else 0.0
    emax = max(effective_alpha_values) if effective_alpha_values else 1.0

    symbols_payload: dict[str, Any] = {}
    summary_counts = {"BOOST": 0, "KEEP": 0, "REDUCE": 0, "DISABLE_CANDIDATE": 0, "DISABLE": 0}
    v31_modes: dict[str, int] = {}
    for symbol, metrics in sorted(pre_metrics.items(), key=lambda item: item[0]):
        previous_status = ""
        if isinstance(previous_symbols.get(symbol), dict):
            previous_status = str(previous_symbols[symbol].get("status") or "")
        alpha_density_norm = _normalize_range(metrics["alpha_density_r_per_hour"], dmin, dmax)
        survival_score = (
            cfg.alpha_density * alpha_density_norm
            + cfg.stability * metrics["stability"]
            + cfg.flip_rate * metrics["flip_rate"]
            + cfg.drawdown_penalty * metrics["drawdown_penalty"]
        )
        survival_score = round(_clamp01(survival_score), 6)
        suggested_status = _status_from_score(survival_score)
        effective_status, applied_now, transition_reasons = _resolve_effective_status(suggested_status, previous_status)
        summary_counts[effective_status] = int(summary_counts.get(effective_status, 0)) + 1
        mode_v31 = _mode_v31_from_score(survival_score)
        v31_modes[mode_v31] = v31_modes.get(mode_v31, 0) + 1
        reason_codes = list(transition_reasons)
        if metrics["alpha_density_r_per_hour"] < 0:
            reason_codes.append("NEGATIVE_ALPHA_DENSITY")
        if metrics["drawdown_penalty"] > 0.6:
            reason_codes.append("HIGH_DRAWDOWN")
        if metrics["flip_rate"] > 0.5:
            reason_codes.append("HIGH_FLIP_RATE")
        if metrics["stability"] >= 0.6:
            reason_codes.append("STABLE")
        if not reason_codes:
            reason_codes.append("NEUTRAL")
        symbols_payload[symbol] = {
            "survival_score": survival_score,
            "effective_alpha": round(metrics["effective_alpha"], 6),
            "status": effective_status,
            "suggested_status": suggested_status,
            "previous_status": previous_status,
            "trading_enabled_next": effective_status not in {"DISABLE"},
            "applied_now": bool(applied_now),
            "reason_codes": reason_codes,
            "mode_v31": mode_v31,
            "components": {
                "alpha_density": round(alpha_density_norm, 6),
                "stability": round(metrics["stability"], 6),
                "flip_rate": round(metrics["flip_rate"], 6),
                "drawdown_penalty": round(metrics["drawdown_penalty"], 6),
            },
            "raw_metrics": {
                "trade_count": int(metrics["trade_count"]),
                "alpha_sum_r": round(metrics["alpha_sum_r"], 6),
                "alpha_density_r_per_hour": round(metrics["alpha_density_r_per_hour"], 6),
                "win_rate": round(metrics["win_rate"], 6),
                "flip_rate": round(metrics["flip_rate"], 6),
                "stability": round(metrics["stability"], 6),
                "max_drawdown_r": round(metrics["max_drawdown_r"], 6),
                "drawdown_penalty": round(metrics["drawdown_penalty"], 6),
                "volatility": round(metrics["volatility"], 6),
                "dominant_regime_share": round(metrics["dominant_regime_share"], 6),
                "active_hours": round(metrics["active_hours"], 4),
            },
        }

    payload = {
        "generated_at_utc": _utc_iso(),
        "scope": "spes_v3",
        "window": window or {},
        "source": {"alpha_surface": source},
        "weights": {
            "alpha_density": cfg.alpha_density,
            "stability": cfg.stability,
            "flip_rate": cfg.flip_rate,
            "drawdown_penalty": cfg.drawdown_penalty,
        },
        "summary": {
            "symbol_count": len(symbols_payload),
            "boost_count": summary_counts["BOOST"],
            "keep_count": summary_counts["KEEP"],
            "reduce_count": summary_counts["REDUCE"],
            "disable_candidate_count": summary_counts["DISABLE_CANDIDATE"],
            "disable_count": summary_counts["DISABLE"],
            "effective_alpha_min": round(min(effective_alpha_values), 6) if effective_alpha_values else 0.0,
            "effective_alpha_max": round(max(effective_alpha_values), 6) if effective_alpha_values else 0.0,
            "v31_active_count": v31_modes.get("ACTIVE", 0),
            "v31_reduced_count": v31_modes.get("REDUCED", 0),
            "v31_observe_count": v31_modes.get("OBSERVE", 0),
        },
        "symbols": symbols_payload,
    }
    return payload
