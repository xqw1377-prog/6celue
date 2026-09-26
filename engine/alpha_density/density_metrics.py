from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any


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


def _summarize_symbol(symbol: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    shadow_rows = [r for r in rows if str(r.get("row_type") or "") == "shadow"]
    trade_rows = [r for r in rows if str(r.get("row_type") or "") == "trade"]
    decision_counter = Counter(str(r.get("decision") or "N/A") for r in shadow_rows)
    regime_counter = Counter(str(r.get("regime") or "UNKNOWN") for r in shadow_rows)
    trade_regime_counter = Counter(str(r.get("regime") or "UNKNOWN") for r in trade_rows)
    exit_counter = Counter(str(r.get("exit_source") or "OTHER") for r in trade_rows)
    pnl_rs = [_safe_float(r.get("pnl_r")) for r in trade_rows]
    pnl_usd = [_safe_float(r.get("realized_pnl_usd")) for r in trade_rows]
    hold_minutes = [_safe_float(r.get("hold_minutes")) for r in trade_rows if _safe_float(r.get("hold_minutes")) > 0.0]
    ts_values = [_safe_int(r.get("ts_ms")) for r in shadow_rows if _safe_int(r.get("ts_ms")) > 0]
    if not ts_values:
        ts_values = [_safe_int(r.get("ts_ms")) for r in trade_rows if _safe_int(r.get("ts_ms")) > 0]
    active_hours = 0.0
    if len(ts_values) >= 2:
        active_hours = max(1.0 / 60.0, (max(ts_values) - min(ts_values)) / 1000.0 / 3600.0)
    elif ts_values:
        active_hours = 1.0 / 60.0
    alpha_sum_r = float(sum(pnl_rs))
    trade_count = len(trade_rows)
    win_count = sum(1 for x in pnl_rs if x > 0.0)
    loss_count = sum(1 for x in pnl_rs if x < 0.0)
    loss_rate = (loss_count / trade_count) if trade_count else 0.0
    expectancy_r = (alpha_sum_r / trade_count) if trade_count else 0.0
    density_r_per_hour = (alpha_sum_r / active_hours) if active_hours > 0 else 0.0
    return {
        "symbol": symbol,
        "trade_count": trade_count,
        "shadow_count": len(shadow_rows),
        "active_hours": round(active_hours, 4),
        "alpha_sum_r": round(alpha_sum_r, 6),
        "realized_pnl_usd_sum": round(float(sum(pnl_usd)), 6),
        "expectancy_r": round(expectancy_r, 6),
        "alpha_density_r_per_hour": round(density_r_per_hour, 6),
        "win_rate": round((win_count / trade_count), 6) if trade_count else 0.0,
        "loss_rate": round(loss_rate, 6),
        "avg_hold_minutes": round((sum(hold_minutes) / len(hold_minutes)), 4) if hold_minutes else 0.0,
        "decision_counts": dict(decision_counter),
        "regime_exposure_counts": dict(regime_counter),
        "trade_regime_counts": dict(trade_regime_counter),
        "exit_source_counts": dict(exit_counter),
        "hermes_exit_count": sum(1 for r in trade_rows if bool(r.get("is_hermes_exit"))),
    }


def compute_alpha_density_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_symbol_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_regime_shadow: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_regime_trade: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_surface: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    trade_rows = [r for r in rows if str(r.get("row_type") or "") == "trade"]
    shadow_rows = [r for r in rows if str(r.get("row_type") or "") == "shadow"]

    for row in rows:
        symbol = str(row.get("symbol") or "").upper()
        if symbol:
            by_symbol_rows[symbol].append(row)
        regime = str(row.get("regime") or "UNKNOWN")
        if str(row.get("row_type") or "") == "shadow":
            by_regime_shadow[regime].append(row)
        elif str(row.get("row_type") or "") == "trade":
            by_regime_trade[regime].append(row)
        key = (str(row.get("r_bin") or ""), str(row.get("v_bin") or ""), str(row.get("a_bin") or ""))
        by_surface[key].append(row)

    symbol_metrics = {
        symbol: _summarize_symbol(symbol, sym_rows)
        for symbol, sym_rows in sorted(by_symbol_rows.items(), key=lambda item: item[0])
    }

    regime_metrics: dict[str, dict[str, Any]] = {}
    for regime in sorted(set(by_regime_shadow.keys()) | set(by_regime_trade.keys())):
        exposures = by_regime_shadow.get(regime, [])
        trades = by_regime_trade.get(regime, [])
        alpha_sum_r = float(sum(_safe_float(r.get("pnl_r")) for r in trades))
        trade_count = len(trades)
        exposure_count = len(exposures)
        regime_metrics[regime] = {
            "regime": regime,
            "trade_count": trade_count,
            "exposure_count": exposure_count,
            "alpha_sum_r": round(alpha_sum_r, 6),
            "expectancy_r": round(alpha_sum_r / trade_count, 6) if trade_count else 0.0,
            "alpha_density_per_exposure": round(alpha_sum_r / exposure_count, 8) if exposure_count else 0.0,
            "alpha_density_per_1000_exposure": round(alpha_sum_r * 1000.0 / exposure_count, 6) if exposure_count else 0.0,
        }

    surface_metrics: list[dict[str, Any]] = []
    for key, items in sorted(by_surface.items(), key=lambda item: item[0]):
        trades = [r for r in items if str(r.get("row_type") or "") == "trade"]
        exposures = [r for r in items if str(r.get("row_type") or "") == "shadow"]
        alpha_sum_r = float(sum(_safe_float(r.get("pnl_r")) for r in trades))
        surface_metrics.append(
            {
                "r_bin": key[0],
                "v_bin": key[1],
                "a_bin": key[2],
                "trade_count": len(trades),
                "exposure_count": len(exposures),
                "alpha_sum_r": round(alpha_sum_r, 6),
                "alpha_density_per_exposure": round(alpha_sum_r / len(exposures), 8) if exposures else 0.0,
            }
        )

    portfolio_alpha_sum_r = float(sum(_safe_float(r.get("pnl_r")) for r in trade_rows))
    total_shadow = len(shadow_rows)
    actionable_shadow = sum(
        1
        for r in shadow_rows
        if str(r.get("decision") or "").upper() in {"ALLOW", "BLOCK", "TRAIL_ONLY", "REDUCE"}
    )
    return {
        "summary": {
            "row_count": len(rows),
            "trade_row_count": len(trade_rows),
            "shadow_row_count": len(shadow_rows),
            "symbol_count": len(symbol_metrics),
            "portfolio_alpha_sum_r": round(portfolio_alpha_sum_r, 6),
            "actionable_shadow_count": actionable_shadow,
            "actionable_shadow_rate": round(actionable_shadow / total_shadow, 6) if total_shadow else 0.0,
        },
        "by_symbol": symbol_metrics,
        "by_regime": regime_metrics,
        "surface": surface_metrics,
    }
