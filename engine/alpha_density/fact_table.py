from __future__ import annotations

import json
from pathlib import Path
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


def _symbol_from_shadow_path(path: Path) -> str:
    stem = str(path.stem or "").replace("_shadow", "").upper().strip()
    if stem.endswith("USDT"):
        return stem
    return f"{stem}USDT" if stem else ""


def _bucket(value: float, *, width: float, clamp: float) -> str:
    v = max(-clamp, min(clamp, _safe_float(value)))
    lo = int(v / width)
    left = lo * width
    right = left + width
    return f"[{left:.2f},{right:.2f})"


def _normalize_shadow_action(value: Any) -> str:
    action = str(value or "").strip().upper()
    return action or "N/A"


def _normalize_exit_source(event_name: str, reason: str) -> str:
    name = str(event_name or "").strip().upper()
    why = str(reason or "").strip().upper()
    if "HERMES" in name or "HERMES" in why:
        return "HERMES"
    if "TRAIL" in name or "TRAIL" in why:
        return "TRAIL"
    if "STOP" in name or "STOP" in why:
        return "STOPLOSS"
    if "LOGIC" in name or "KILL" in why:
        return "LOGIC"
    if "REDUCE" in name:
        return "REDUCE"
    if name.startswith("CLOSE_"):
        return "CLOSE"
    return "OTHER"


def load_shadow_records(
    shadow_dir: Path,
    *,
    symbols: set[str] | None = None,
    start_ts_ms: int = 0,
    end_ts_ms: int = 0,
) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    if not shadow_dir.exists():
        return out
    for path in sorted(shadow_dir.glob("*_shadow.jsonl")):
        symbol = _symbol_from_shadow_path(path)
        if not symbol:
            continue
        if symbols and symbol not in symbols:
            continue
        rows: list[dict[str, Any]] = []
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    ts_ms = _safe_int(obj.get("timestamp_ms"))
                    if start_ts_ms > 0 and ts_ms > 0 and ts_ms < start_ts_ms:
                        continue
                    if end_ts_ms > 0 and ts_ms > 0 and ts_ms > end_ts_ms:
                        continue
                    rows.append(obj)
        except Exception:
            continue
        if rows:
            out[symbol] = rows
    return out


def _shadow_row(symbol: str, record: dict[str, Any]) -> dict[str, Any]:
    ts_ms = _safe_int(record.get("timestamp_ms"))
    r_value = _safe_float(record.get("r"))
    v_value = _safe_float(record.get("v"))
    a_value = _safe_float(record.get("a"))
    return {
        "row_type": "shadow",
        "ts_ms": ts_ms,
        "symbol": symbol,
        "regime": str(record.get("regime_state") or "").strip().upper(),
        "decision": _normalize_shadow_action(record.get("entry_action")),
        "executed": False,
        "side": "",
        "pnl_r": 0.0,
        "realized_pnl_usd": 0.0,
        "mfe_r": 0.0,
        "mae_r": 0.0,
        "hold_minutes": 0.0,
        "exit_source": "",
        "is_hermes_exit": False,
        "is_orphan_adopted": False,
        "is_sync_trade": False,
        "r_value": r_value,
        "v_value": v_value,
        "a_value": a_value,
        "r_bin": _bucket(r_value, width=0.25, clamp=1.0),
        "v_bin": _bucket(v_value, width=0.05, clamp=0.5),
        "a_bin": _bucket(a_value, width=0.05, clamp=0.5),
        "field_policy_state": str(record.get("regime_state") or "").strip().upper(),
        "field_policy_action": _normalize_shadow_action(record.get("entry_action")),
        "field_policy_mult": _safe_float(record.get("size_mult"), 0.0),
        "signal_ts_ms": ts_ms,
        "fill_ts_ms": ts_ms,
        "close_ts_ms": 0,
        "entry_price": 0.0,
        "close_price": 0.0,
        "notional": 0.0,
        "leverage": 0,
        "quantity": 0.0,
        "close_ratio": 0.0,
        "trend_alignment": "",
        "reason": str(record.get("reason") or ""),
        "strategy_version": "",
        "param_hash": "",
    }


def _trade_row(event: dict[str, Any], open_context: dict[str, Any] | None) -> dict[str, Any]:
    open_ctx = open_context or {}
    signal_ts_ms = _safe_int(event.get("signal_ts_ms")) or _safe_int(open_ctx.get("signal_ts_ms"))
    fill_ts_ms = _safe_int(event.get("fill_ts_ms")) or _safe_int(open_ctx.get("fill_ts_ms")) or signal_ts_ms
    close_ts_ms = _safe_int(event.get("ts_ms"))
    entry_price = _safe_float(event.get("entry_price")) or _safe_float(open_ctx.get("entry_price"))
    close_price = _safe_float(event.get("close_price"))
    r_value = _safe_float(event.get("open_regime_score"), _safe_float(open_ctx.get("open_regime_score")))
    v_value = _safe_float(event.get("open_regime_velocity"), _safe_float(open_ctx.get("open_regime_velocity")))
    a_value = _safe_float(event.get("open_regime_acceleration"), _safe_float(open_ctx.get("open_regime_acceleration")))
    decision = str(event.get("open_field_policy_action") or open_ctx.get("open_field_policy_action") or "EXECUTED").upper()
    regime = str(event.get("open_field_policy_state") or open_ctx.get("open_field_policy_state") or event.get("open_regime") or open_ctx.get("open_regime") or "").upper()
    exit_source = _normalize_exit_source(str(event.get("event") or ""), str(event.get("reason") or ""))
    hold_minutes = 0.0
    if close_ts_ms > 0 and fill_ts_ms > 0 and close_ts_ms >= fill_ts_ms:
        hold_minutes = (close_ts_ms - fill_ts_ms) / 1000.0 / 60.0
    return {
        "row_type": "trade",
        "ts_ms": close_ts_ms,
        "symbol": str(event.get("symbol") or "").upper(),
        "regime": regime,
        "decision": decision,
        "executed": True,
        "side": str(event.get("side") or open_ctx.get("side") or "").upper(),
        "pnl_r": _safe_float(event.get("pnl_r")),
        "realized_pnl_usd": _safe_float(event.get("realized_pnl_usd")),
        "mfe_r": 0.0,
        "mae_r": 0.0,
        "hold_minutes": hold_minutes,
        "exit_source": exit_source,
        "is_hermes_exit": exit_source == "HERMES",
        "is_orphan_adopted": False,
        "is_sync_trade": False,
        "r_value": r_value,
        "v_value": v_value,
        "a_value": a_value,
        "r_bin": _bucket(r_value, width=0.25, clamp=1.0),
        "v_bin": _bucket(v_value, width=0.05, clamp=0.5),
        "a_bin": _bucket(a_value, width=0.05, clamp=0.5),
        "field_policy_state": regime,
        "field_policy_action": decision,
        "field_policy_mult": _safe_float(event.get("open_field_policy_mult"), _safe_float(open_ctx.get("open_field_policy_mult"), 0.0)),
        "signal_ts_ms": signal_ts_ms,
        "fill_ts_ms": fill_ts_ms,
        "close_ts_ms": close_ts_ms,
        "entry_price": entry_price,
        "close_price": close_price,
        "notional": _safe_float(event.get("notional"), _safe_float(open_ctx.get("notional"))),
        "leverage": _safe_int(event.get("leverage"), _safe_int(open_ctx.get("leverage"))),
        "quantity": _safe_float(event.get("quantity"), _safe_float(open_ctx.get("quantity"))),
        "close_ratio": _safe_float(event.get("close_ratio"), 1.0),
        "trend_alignment": str(event.get("trend_alignment") or open_ctx.get("trend_alignment") or ""),
        "reason": str(event.get("reason") or ""),
        "strategy_version": "",
        "param_hash": "",
    }


def build_alpha_surface_rows(
    *,
    report: dict[str, Any],
    shadow_records_by_symbol: dict[str, list[dict[str, Any]]] | None = None,
    strategy_version: str = "",
    param_hash: str = "",
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    symbols: set[str] = set()
    shadow_records_by_symbol = shadow_records_by_symbol or {}
    events = report.get("events") if isinstance(report.get("events"), list) else []

    open_by_symbol: dict[str, dict[str, Any]] = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        symbol = str(event.get("symbol") or "").upper().strip()
        if not symbol:
            continue
        symbols.add(symbol)
        event_name = str(event.get("event") or "").upper()
        action = str(event.get("action") or "").lower()
        if event_name.startswith("OPEN_") and action in {"submitted", "executed", "filled"}:
            open_by_symbol[symbol] = dict(event)
            continue
        if not event_name.startswith("CLOSE_"):
            continue
        if action != "executed":
            continue
        close_ratio = _safe_float(event.get("close_ratio"), 1.0)
        if close_ratio < 0.999:
            continue
        row = _trade_row(event, open_by_symbol.get(symbol))
        row["strategy_version"] = strategy_version
        row["param_hash"] = param_hash
        rows.append(row)
        open_by_symbol.pop(symbol, None)

    for symbol, items in shadow_records_by_symbol.items():
        symbols.add(symbol)
        for record in items:
            row = _shadow_row(symbol, record)
            row["strategy_version"] = strategy_version
            row["param_hash"] = param_hash
            rows.append(row)

    rows.sort(key=lambda item: (str(item.get("symbol") or ""), _safe_int(item.get("ts_ms"))))
    return rows
