"""Wallet-aligned daily ledger: Binance income + fills must explain wallet delta.

Truth formula (USDT-M):
  wallet_delta ≈ Σ(income)   where income includes REALIZED_PNL, COMMISSION,
  FUNDING_FEE, TRANSFER, … from /fapi/v1/income

Local trades.jsonl is secondary; HIST_SYNC/V5 rows are matched to exchange fills
for per-trade display, but day totals always prefer exchange income.
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

CST = timezone(timedelta(hours=8))


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(default)


def local_day_bounds_ms(*, now: float | None = None) -> tuple[int, int, str]:
    ts = float(now if now is not None else time.time())
    local = datetime.fromtimestamp(ts, CST)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    day = start.strftime("%Y-%m-%d")
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000) - 1, day


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except Exception:
            continue
    return rows


def equity_window_delta(
    snapshots: list[dict[str, Any]],
    *,
    start_ts: float,
    end_ts: float,
) -> dict[str, float | None]:
    in_win = [r for r in snapshots if start_ts <= _safe_float(r.get("ts")) <= end_ts]
    if not in_win:
        return {"wallet0": None, "wallet1": None, "wallet_delta": None, "equity_delta": None, "upnl_delta": None}
    first, last = in_win[0], in_win[-1]
    w0 = _safe_float(first.get("wallet"))
    w1 = _safe_float(last.get("wallet"))
    e0 = _safe_float(first.get("equity"))
    e1 = _safe_float(last.get("equity"))
    u0 = _safe_float(first.get("upnl"))
    u1 = _safe_float(last.get("upnl"))
    return {
        "wallet0": w0,
        "wallet1": w1,
        "wallet_delta": w1 - w0,
        "equity_delta": e1 - e0,
        "upnl_delta": u1 - u0,
        "first_ts": _safe_float(first.get("ts")),
        "last_ts": _safe_float(last.get("ts")),
    }


def summarize_income(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_type: dict[str, float] = defaultdict(float)
    by_symbol_pnl: dict[str, float] = defaultdict(float)
    by_symbol_fee: dict[str, float] = defaultdict(float)
    by_symbol_funding: dict[str, float] = defaultdict(float)
    trades: list[dict[str, Any]] = []
    for r in rows:
        typ = str(r.get("incomeType") or "").upper()
        amt = _safe_float(r.get("income"))
        sym = str(r.get("symbol") or "").upper()
        by_type[typ] += amt
        if typ == "REALIZED_PNL":
            by_symbol_pnl[sym or "_"] += amt
            trades.append(
                {
                    "ts": _safe_float(r.get("time")) / 1000.0,
                    "symbol": sym,
                    "income_type": typ,
                    "amount": round(amt, 8),
                    "tran_id": r.get("tranId"),
                    "trade_id": r.get("tradeId"),
                    "info": str(r.get("info") or ""),
                }
            )
        elif typ == "COMMISSION":
            by_symbol_fee[sym or "_"] += amt  # usually negative
        elif typ == "FUNDING_FEE":
            by_symbol_funding[sym or "_"] += amt
    total = sum(by_type.values())
    return {
        "by_type": {k: round(v, 8) for k, v in sorted(by_type.items())},
        "total_income": round(total, 8),
        "realized_pnl": round(by_type.get("REALIZED_PNL", 0.0), 8),
        "commission": round(by_type.get("COMMISSION", 0.0), 8),
        "funding": round(by_type.get("FUNDING_FEE", 0.0), 8),
        "transfer": round(by_type.get("TRANSFER", 0.0), 8),
        "by_symbol_pnl": {k: round(v, 8) for k, v in sorted(by_symbol_pnl.items()) if abs(v) > 1e-12},
        "by_symbol_fee": {k: round(v, 8) for k, v in sorted(by_symbol_fee.items()) if abs(v) > 1e-12},
        "by_symbol_funding": {k: round(v, 8) for k, v in sorted(by_symbol_funding.items()) if abs(v) > 1e-12},
        "realized_rows": trades,
    }


def summarize_local_trades(trades: list[dict[str, Any]], *, start_ts: float, end_ts: float) -> dict[str, Any]:
    buckets: dict[str, dict[str, float]] = defaultdict(lambda: {"n": 0.0, "pnl": 0.0, "fee": 0.0})
    for t in trades:
        ca = _safe_float(t.get("closed_at"))
        if ca < start_ts or ca > end_ts:
            continue
        st = str(t.get("signal_type") or "UNKNOWN")
        buckets[st]["n"] += 1
        buckets[st]["pnl"] += _safe_float(t.get("pnl_usd"))
        buckets[st]["fee"] += _safe_float(t.get("fee_usd"))
    return {
        k: {"n": int(v["n"]), "pnl": round(v["pnl"], 8), "fee": round(v["fee"], 8)}
        for k, v in sorted(buckets.items())
    }


def build_day_ledger(
    *,
    income_rows: list[dict[str, Any]],
    equity_snaps: list[dict[str, Any]],
    local_trades: list[dict[str, Any]],
    start_ms: int,
    end_ms: int,
    day: str,
) -> dict[str, Any]:
    start_ts = start_ms / 1000.0
    end_ts = end_ms / 1000.0
    income = summarize_income(income_rows)
    eq = equity_window_delta(equity_snaps, start_ts=start_ts, end_ts=end_ts)
    local = summarize_local_trades(local_trades, start_ts=start_ts, end_ts=end_ts)
    wallet_delta = eq.get("wallet_delta")
    income_total = float(income.get("total_income") or 0.0)
    residual = None if wallet_delta is None else float(wallet_delta) - income_total
    # Strategy-only local (exclude hist/sync)
    strat_pnl = 0.0
    strat_n = 0
    for k, v in local.items():
        ku = str(k).upper()
        if "HIST" in ku or "SYNC" in ku:
            continue
        strat_pnl += float(v.get("pnl") or 0.0)
        strat_n += int(v.get("n") or 0)
    return {
        "day": day,
        "tz": "Asia/Shanghai",
        "generated_at": time.time(),
        "window_ms": {"start": start_ms, "end": end_ms},
        "wallet": eq,
        "exchange_income": income,
        "local_trades_by_type": local,
        "strategy_local_pnl": round(strat_pnl, 8),
        "strategy_local_n": strat_n,
        "recon": {
            "wallet_delta": None if wallet_delta is None else round(float(wallet_delta), 8),
            "income_total": round(income_total, 8),
            "residual_wallet_minus_income": None if residual is None else round(float(residual), 8),
            "aligned": bool(residual is not None and abs(float(residual)) < 1.0),
            "note": (
                "钱包日变化应对齐 Σ(income)。"
                "residual 过大通常是快照缺口/划转未计入/尚未拉取完整 income。"
            ),
        },
    }


async def fetch_day_income(client: Any, *, start_ms: int, end_ms: int) -> list[dict[str, Any]]:
    return await client.get_income(start_time_ms=start_ms, end_time_ms=end_ms, limit=1000, page_limit=30)


async def fetch_day_user_trades(
    client: Any,
    symbols: list[str],
    *,
    start_ms: int,
    end_ms: int,
) -> list[dict[str, Any]]:
    """Optional fill-level detail (for per-order matching)."""
    out: list[dict[str, Any]] = []
    for sym in symbols:
        try:
            rows = await client.get_user_trades(
                sym,
                limit=1000,
                start_time_ms=start_ms,
                end_time_ms=end_ms,
            )
        except Exception:
            continue
        for r in rows:
            if isinstance(r, dict):
                r = dict(r)
                r["symbol"] = str(r.get("symbol") or sym).upper()
                out.append(r)
    return out


def write_ledger(path: Path, ledger: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
    # also append a one-line history
    hist = path.parent / "wallet_day_ledger.jsonl"
    with hist.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.time(), **{k: ledger.get(k) for k in ("day", "recon", "exchange_income")}}, ensure_ascii=False) + "\n")


def load_ledger(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _is_hist_or_sync_row(t: dict[str, Any]) -> bool:
    st = str(t.get("signal_type") or "").upper()
    if "HIST" in st or "SYNC" in st:
        return True
    if bool(t.get("invalid_for_parity")):
        return True
    reason = str(t.get("exit_reason_cn") or "")
    if reason in {"断线同步", "交易所侧平仓同步", "历史补账"}:
        return True
    return False


def match_local_vs_exchange(
    *,
    local_trades: list[dict[str, Any]],
    income_rows: list[dict[str, Any]],
    fills: list[dict[str, Any]],
    start_ms: int,
    end_ms: int,
) -> dict[str, Any]:
    """Per-close alignment: local V5 rows vs exchange realized + commission by orderId."""
    start_ts = start_ms / 1000.0
    end_ts = end_ms / 1000.0

    # Aggregate fills by (symbol, orderId)
    by_order: dict[tuple[str, int], dict[str, Any]] = {}
    for f in fills:
        try:
            ts_ms = int(f.get("time") or 0)
        except (TypeError, ValueError):
            ts_ms = 0
        if ts_ms < start_ms or ts_ms > end_ms:
            continue
        sym = str(f.get("symbol") or "").upper()
        try:
            oid = int(f.get("orderId") or 0)
        except (TypeError, ValueError):
            oid = 0
        if not sym or oid <= 0:
            continue
        key = (sym, oid)
        bucket = by_order.get(key)
        if bucket is None:
            bucket = {
                "symbol": sym,
                "order_id": oid,
                "realized_pnl": 0.0,
                "commission": 0.0,
                "qty": 0.0,
                "ts": ts_ms / 1000.0,
                "n_fills": 0,
            }
            by_order[key] = bucket
        bucket["realized_pnl"] += _safe_float(f.get("realizedPnl"))
        bucket["commission"] += abs(_safe_float(f.get("commission")))
        bucket["qty"] += abs(_safe_float(f.get("qty")))
        bucket["n_fills"] += 1
        bucket["ts"] = max(float(bucket["ts"]), ts_ms / 1000.0)

    # Prefer closes (realized != 0); keep opens only for fee completeness later
    exchange_closes = {
        k: v for k, v in by_order.items() if abs(float(v.get("realized_pnl") or 0.0)) > 1e-12
    }

    local_day: list[dict[str, Any]] = []
    for t in local_trades:
        ca = _safe_float(t.get("closed_at"))
        if ca > 1_000_000_000_000:
            ca = ca / 1000.0
        if ca < start_ts or ca > end_ts:
            continue
        if _is_hist_or_sync_row(t):
            continue
        local_day.append(t)

    matched: list[dict[str, Any]] = []
    used_orders: set[tuple[str, int]] = set()
    local_only: list[dict[str, Any]] = []
    pnl_gap_sum = 0.0
    fee_gap_sum = 0.0

    for t in local_day:
        sym = str(t.get("symbol") or "").upper()
        try:
            oid = int(t.get("order_id") or 0)
        except (TypeError, ValueError):
            oid = 0
        local_pnl = _safe_float(t.get("pnl_usd"))
        local_fee = _safe_float(t.get("fee_usd"))
        ex = exchange_closes.get((sym, oid)) if oid > 0 else None
        if ex is None and oid <= 0:
            # soft match: same symbol, closest time within 120s
            best = None
            best_dt = 1e18
            ca = _safe_float(t.get("closed_at"))
            if ca > 1_000_000_000_000:
                ca = ca / 1000.0
            for k, v in exchange_closes.items():
                if k[0] != sym or k in used_orders:
                    continue
                dt = abs(float(v.get("ts") or 0.0) - ca)
                if dt < best_dt and dt <= 120.0:
                    best_dt = dt
                    best = (k, v)
            if best is not None:
                k, ex = best
                oid = int(k[1])
        if ex is None:
            local_only.append(
                {
                    "symbol": sym,
                    "order_id": oid,
                    "local_pnl": round(local_pnl, 8),
                    "local_fee": round(local_fee, 8),
                    "signal_type": str(t.get("signal_type") or ""),
                    "closed_at": _safe_float(t.get("closed_at")),
                }
            )
            continue
        key = (sym, int(ex["order_id"]))
        used_orders.add(key)
        ex_pnl = float(ex.get("realized_pnl") or 0.0)
        ex_fee = float(ex.get("commission") or 0.0)
        pnl_gap = local_pnl - ex_pnl
        fee_gap = local_fee - ex_fee
        pnl_gap_sum += pnl_gap
        fee_gap_sum += fee_gap
        matched.append(
            {
                "symbol": sym,
                "order_id": int(ex["order_id"]),
                "local_pnl": round(local_pnl, 8),
                "exchange_pnl": round(ex_pnl, 8),
                "pnl_gap": round(pnl_gap, 8),
                "local_fee": round(local_fee, 8),
                "exchange_fee": round(ex_fee, 8),
                "fee_gap": round(fee_gap, 8),
                "aligned": abs(pnl_gap) < 0.05 and (local_fee <= 1e-9 or abs(fee_gap) < 0.05),
            }
        )

    exchange_only = []
    for k, v in exchange_closes.items():
        if k in used_orders:
            continue
        exchange_only.append(
            {
                "symbol": k[0],
                "order_id": k[1],
                "exchange_pnl": round(float(v.get("realized_pnl") or 0.0), 8),
                "exchange_fee": round(float(v.get("commission") or 0.0), 8),
                "ts": float(v.get("ts") or 0.0),
            }
        )

    # Income realized vs fill realized (sanity)
    income_realized = sum(
        _safe_float(r.get("income"))
        for r in income_rows
        if str(r.get("incomeType") or "").upper() == "REALIZED_PNL"
        and start_ms <= int(r.get("time") or 0) <= end_ms
    )
    fill_realized = sum(float(v.get("realized_pnl") or 0.0) for v in exchange_closes.values())

    return {
        "matched_n": len(matched),
        "local_only_n": len(local_only),
        "exchange_only_n": len(exchange_only),
        "pnl_gap_sum": round(pnl_gap_sum, 8),
        "fee_gap_sum": round(fee_gap_sum, 8),
        "income_vs_fills_realized_gap": round(income_realized - fill_realized, 8),
        "matched": matched[:200],
        "local_only": local_only[:100],
        "exchange_only": exchange_only[:100],
    }
