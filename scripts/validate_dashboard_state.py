from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


def _is_finite_number(x: Any) -> bool:
    try:
        return math.isfinite(float(x))
    except Exception:
        return False


def _as_float(x: Any, default: float = 0.0) -> float:
    try:
        return float(x)
    except Exception:
        return default


def _as_int(x: Any, default: int = 0) -> int:
    try:
        return int(x)
    except Exception:
        return default


def _utc_now_ts() -> float:
    return datetime.now(timezone.utc).timestamp()


def _deduplicated_trades(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_key: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for t in trades:
        sym = str(t.get("symbol") or "").upper().strip()
        closed_at = float(t.get("closed_at") or 0.0)
        if not sym or closed_at <= 0:
            continue
        k = (sym, int(closed_at // 180))
        by_key.setdefault(k, []).append(t)

    out: list[dict[str, Any]] = []
    for _, bucket in sorted(by_key.items(), key=lambda x: (x[0][0], x[0][1])):
        if len(bucket) == 1:
            out.append(bucket[0])
            continue
        nonzero = [t for t in bucket if abs(float(t.get("pnl_usd") or 0.0)) > 1e-12]
        if nonzero:
            preferred = [t for t in nonzero if str(t.get("signal_type") or "").upper() in {"V5_HIST_SYNC", "V5_SYNC_TRADE_MATCH", "V5_SYNC_ORDER_MATCH"}]
            candidates = preferred or nonzero
            best = max(candidates, key=lambda t: abs(float(t.get("pnl_usd") or 0.0)))
            out.append(best)
        else:
            best = max(bucket, key=lambda t: abs(float(t.get("pnl_usd") or 0.0)))
            out.append(best)
    out.sort(key=lambda t: (float(t.get("closed_at") or 0.0), float(t.get("opened_at") or 0.0)))
    return out


@dataclass
class ValidationResult:
    ok: bool
    errors: list[str]
    warnings: list[str]
    metrics: dict[str, Any]


def _validate_state(state: dict[str, Any]) -> ValidationResult:
    errors: list[str] = []
    warnings: list[str] = []
    metrics: dict[str, Any] = {}

    agents = state.get("agents")
    trades = state.get("trades")
    signals = state.get("signals")
    balance = state.get("balance") or {}
    exchange_positions = state.get("exchange_positions") or {}
    price_history = state.get("price_history") or {}

    if not isinstance(agents, dict):
        errors.append("state.agents missing or not a dict")
        agents = {}
    if not isinstance(trades, list):
        errors.append("state.trades missing or not a list")
        trades = []
    if not isinstance(signals, list):
        errors.append("state.signals missing or not a list")
        signals = []
    if not isinstance(balance, dict):
        errors.append("state.balance missing or not a dict")
        balance = {}
    if not isinstance(exchange_positions, dict):
        errors.append("state.exchange_positions missing or not a dict")
        exchange_positions = {}
    if not isinstance(price_history, dict):
        errors.append("state.price_history missing or not a dict")
        price_history = {}

    metrics["agents_count"] = len(agents)
    metrics["trades_raw_count"] = len(trades)
    metrics["signals_count"] = len(signals)

    now_ts = _utc_now_ts()
    last_update = _as_float(state.get("last_update"), 0.0)
    if last_update <= 0:
        warnings.append("state.last_update missing or <= 0")
    else:
        age = max(0.0, now_ts - last_update)
        metrics["last_update_age_sec"] = age
        if age > 600:
            warnings.append(f"state.last_update stale: {age:.0f}s")

    total_balance = _as_float(balance.get("total_balance"), 0.0)
    wallet_balance = _as_float(balance.get("wallet_balance"), 0.0)
    unrealized_pnl = _as_float(balance.get("unrealized_pnl"), 0.0)
    margin_used = _as_float(balance.get("margin_used"), 0.0)
    available_balance = _as_float(balance.get("available_balance"), 0.0)
    if any(not _is_finite_number(x) for x in [total_balance, wallet_balance, unrealized_pnl, margin_used, available_balance]):
        errors.append("balance fields contain non-finite values")
    if total_balance < -1e-6:
        errors.append(f"balance.total_balance negative: {total_balance}")
    if wallet_balance < -1e-6:
        warnings.append(f"balance.wallet_balance negative: {wallet_balance}")
    if margin_used < -1e-6:
        warnings.append(f"balance.margin_used negative: {margin_used}")

    metrics["equity_usd"] = total_balance + unrealized_pnl

    managed_open = 0
    for sym, a in agents.items():
        if not isinstance(a, dict):
            warnings.append(f"agent[{sym}] not a dict")
            continue
        symbol = str(a.get("symbol") or sym or "").upper().strip()
        if not symbol:
            warnings.append(f"agent[{sym}] missing symbol")
        if a.get("position_open") is True:
            managed_open += 1
            entry = _as_float(a.get("position_entry"), 0.0)
            qty = _as_float(a.get("position_qty"), 0.0)
            sl = _as_float(a.get("position_sl"), 0.0)
            if entry <= 0 or qty == 0:
                errors.append(f"agent[{symbol}] position_open but entry/qty invalid: entry={entry} qty={qty}")
            if sl <= 0:
                warnings.append(f"agent[{symbol}] position_open but position_sl<=0")

        ts = _as_float(a.get("timestamp"), 0.0)
        if ts > 0 and now_ts - ts > 600:
            warnings.append(f"agent[{symbol}] snapshot stale: {(now_ts - ts):.0f}s")

    exchange_open = 0
    for sym, p in exchange_positions.items():
        if not isinstance(p, dict):
            warnings.append(f"exchange_positions[{sym}] not a dict")
            continue
        qty = _as_float(p.get("quantity"), 0.0)
        if abs(qty) > 1e-12:
            exchange_open += 1
            entry = _as_float(p.get("entry_price"), 0.0)
            mark = _as_float(p.get("mark_price"), 0.0)
            if entry <= 0 or mark <= 0:
                warnings.append(f"exchange_positions[{sym}] open but entry/mark invalid: entry={entry} mark={mark}")

    metrics["open_positions_managed"] = managed_open
    metrics["open_positions_exchange"] = exchange_open
    if managed_open != exchange_open:
        warnings.append(f"position mismatch: managed_open={managed_open} exchange_open={exchange_open}")

    valid_trades = []
    for i, t in enumerate(trades):
        if not isinstance(t, dict):
            warnings.append(f"trade[{i}] not a dict")
            continue
        closed_at = _as_float(t.get("closed_at"), 0.0)
        if closed_at <= 0:
            continue
        valid_trades.append(t)
        sym = str(t.get("symbol") or "").upper().strip()
        if not sym:
            errors.append(f"trade[{i}] missing symbol")
        ep = _as_float(t.get("entry_price"), 0.0)
        xp = _as_float(t.get("exit_price"), 0.0)
        qty = _as_float(t.get("quantity"), 0.0)
        pnl = _as_float(t.get("pnl_usd"), 0.0)
        opened_at = _as_float(t.get("opened_at"), 0.0)
        if ep <= 0 or xp <= 0 or qty == 0:
            warnings.append(f"trade[{sym}] has invalid price/qty: entry={ep} exit={xp} qty={qty}")
        if not _is_finite_number(pnl):
            errors.append(f"trade[{sym}] pnl non-finite: {t.get('pnl_usd')}")
        if opened_at > 0 and opened_at > closed_at + 1e-6:
            warnings.append(f"trade[{sym}] opened_at > closed_at")
        outcome = str(t.get("outcome") or "").lower().strip()
        if outcome and outcome not in {"tp", "sl", "open"}:
            warnings.append(f"trade[{sym}] unexpected outcome: {outcome}")

    dedup = _deduplicated_trades(valid_trades)
    metrics["trades_closed_count"] = len(valid_trades)
    metrics["trades_dedup_count"] = len(dedup)
    if len(dedup) > len(valid_trades):
        errors.append("dedup trades count > raw closed trades count")

    total = len(dedup)
    wins = sum(1 for t in dedup if str(t.get("outcome") or "").lower().strip() == "tp")
    win_rate = (wins / total * 100.0) if total > 0 else 0.0
    metrics["win_rate_all_pct"] = win_rate
    metrics["pnl_all_usd"] = sum(_as_float(t.get("pnl_usd"), 0.0) for t in dedup)

    start_of_today_utc = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    today = [t for t in dedup if _as_float(t.get("closed_at"), 0.0) >= start_of_today_utc]
    total_today = len(today)
    wins_today = sum(1 for t in today if str(t.get("outcome") or "").lower().strip() == "tp")
    metrics["trades_today_count"] = total_today
    metrics["win_rate_today_pct"] = (wins_today / total_today * 100.0) if total_today > 0 else 0.0
    metrics["pnl_today_usd"] = sum(_as_float(t.get("pnl_usd"), 0.0) for t in today)

    for sym, pts in price_history.items():
        if not isinstance(pts, list):
            warnings.append(f"price_history[{sym}] not a list")
            continue
        if len(pts) > 2000:
            warnings.append(f"price_history[{sym}] too long: {len(pts)}")
        prev_ts = None
        for j, p in enumerate(pts[:50]):
            if not (isinstance(p, (list, tuple)) and len(p) == 2):
                warnings.append(f"price_history[{sym}][{j}] invalid point")
                break
            ts = _as_float(p[0], 0.0)
            px = _as_float(p[1], 0.0)
            if ts <= 0 or px <= 0:
                warnings.append(f"price_history[{sym}][{j}] non-positive ts/price")
                break
            if prev_ts is not None and ts < prev_ts:
                warnings.append(f"price_history[{sym}] timestamps not monotonic")
                break
            prev_ts = ts

    ok = len(errors) == 0
    return ValidationResult(ok=ok, errors=errors, warnings=warnings, metrics=metrics)


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default=str(Path("state_live") / "state.json"))
    ap.add_argument("--out", default=str(Path("docs") / "baselines" / "dashboard_validation.json"))
    args = ap.parse_args()

    state_path = Path(args.state)
    out_path = Path(args.out)

    raw = json.loads(state_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise SystemExit("state.json is not a JSON object")

    r = _validate_state(raw)
    payload = {
        "ok": r.ok,
        "errors": r.errors,
        "warnings": r.warnings,
        "metrics": r.metrics,
    }
    _write_json(out_path, payload)

    if not r.ok:
        raise SystemExit(f"Dashboard state validation failed: {len(r.errors)} errors (report: {out_path})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
