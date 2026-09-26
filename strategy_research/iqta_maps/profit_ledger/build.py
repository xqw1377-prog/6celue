"""Build research profit ledger snapshot (read-only inputs)."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from strategy_research.iqta_maps.contracts import (
    IncomeSourceKind,
    ReconcileStatus,
    SymbolRole,
    research_output_envelope,
)
from strategy_research.iqta_maps.profit_ledger.accounting import (
    UNKNOWN,
    classify_income_type,
    dedupe_cashflows,
    period_total_usd,
    pnl_r,
    split_unallocated,
)
from strategy_research.iqta_maps.profit_ledger.dedupe import book_row_key
from strategy_research.iqta_maps.profit_ledger.provenance import provenance_block
from strategy_research.iqta_maps.profit_ledger.sources import (
    load_exchange_trade_book,
    load_local_trades,
    load_wallet_day_ledger,
)
from strategy_research.iqta_maps.universe import load_universe_registry

NOT_COMPUTED = "NOT_COMPUTED"


def _day_window_from_ledger(ledger: dict[str, Any] | None) -> tuple[str, int, int]:
    if not ledger:
        return "", 0, 0
    day = str(ledger.get("day") or "")
    win = ledger.get("window_ms") if isinstance(ledger.get("window_ms"), dict) else {}
    return day, int(win.get("start") or 0), int(win.get("end") or 0)


def _in_window(ts_s: float, start_ms: int, end_ms: int) -> bool:
    if start_ms and ts_s * 1000 < start_ms:
        return False
    if end_ms and ts_s * 1000 > end_ms:
        return False
    return True


def _wallet_income_rows(ledger: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not ledger:
        return []
    inc = ledger.get("exchange_income")
    if not isinstance(inc, dict):
        return []
    rows = inc.get("realized_rows")
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _book_as_cashflows(book: list[dict[str, Any]], start_ms: int, end_ms: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in book:
        ts = float(row.get("ts") or 0.0)
        if not _in_window(ts, start_ms, end_ms):
            continue
        out.append(
            {
                "symbol": str(row.get("symbol") or "").upper(),
                "income_type": str(row.get("income_type") or "REALIZED_PNL"),
                "amount": float(row.get("realized") or row.get("amount") or 0.0),
                "trade_id": str(row.get("trade_id") or row.get("info") or ""),
                "tran_id": row.get("tran_id"),
                "ts": ts,
            }
        )
    return out


def _local_trades_summary(trades: list[dict[str, Any]], start_ms: int, end_ms: int) -> dict[str, Any]:
    by_sym: dict[str, float] = defaultdict(float)
    n_known = 0
    n_unknown = 0
    n_adopted_unknown = 0
    for t in trades:
        closed = float(t.get("closed_at") or 0.0)
        if closed <= 0 or not _in_window(closed, start_ms, end_ms):
            continue
        sym = str(t.get("symbol") or "").upper()
        if not sym:
            continue
        invalid = str(t.get("invalid_reason") or "")
        if t.get("pnl_known") is False or "missing:open_fill" in invalid:
            n_unknown += 1
            if "adopt" in invalid.lower() or not float(t.get("open_fill_qty") or 0.0):
                n_adopted_unknown += 1
            continue
        n_known += 1
        by_sym[sym] += float(t.get("pnl_usd") or 0.0)
    return {
        "by_symbol_pnl_usd": dict(by_sym),
        "n_rows_in_window": n_known + n_unknown,
        "n_pnl_known": n_known,
        "n_pnl_unknown": n_unknown,
        "n_adopted_or_cost_unknown": n_adopted_unknown,
        "source": IncomeSourceKind.LOCAL_TRADES_JSONL.value,
        "truth_role": "parity_narrative_pending_reconcile",
    }


def _fee_maps(ledger: dict[str, Any] | None) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = defaultdict(lambda: {"commission_usd": 0.0, "funding_usd": 0.0, "rebate_usd": 0.0})
    if not ledger:
        return out
    inc = ledger.get("exchange_income")
    if not isinstance(inc, dict):
        return out
    for sym, v in (inc.get("by_symbol_fee") or {}).items():
        s = str(sym or "").upper()
        if s and s not in {"_", "UNALLOCATED"}:
            out[s]["commission_usd"] += float(v or 0.0)
    for sym, v in (inc.get("by_symbol_funding") or {}).items():
        s = str(sym or "").upper()
        if s and s not in {"_", "UNALLOCATED"}:
            out[s]["funding_usd"] += float(v or 0.0)
    return out


def build_profit_ledger_snapshot(
    *,
    state_dir: Path,
    account_scope: str = "live_demo",
    run_id: str | None = None,
) -> dict[str, Any]:
    state_dir = Path(state_dir).expanduser().resolve()
    ledger = load_wallet_day_ledger(state_dir)
    day, start_ms, end_ms = _day_window_from_ledger(ledger)
    book = load_exchange_trade_book(state_dir)
    trades = load_local_trades(state_dir)
    universe = load_universe_registry(state_dir=state_dir)

    raw_book_cf = _book_as_cashflows(book, start_ms, end_ms)
    raw_count = len(book) + len(_wallet_income_rows(ledger))
    book_unique, book_dropped = dedupe_cashflows(raw_book_cf, account_scope=account_scope)
    wallet_realized = _wallet_income_rows(ledger)
    wallet_unique, wallet_dropped = dedupe_cashflows(wallet_realized, account_scope=account_scope)

    overlap = {book_row_key(r, account_scope=account_scope) for r in book_unique} & {
        book_row_key(r, account_scope=account_scope) for r in wallet_unique
    }

    realized_by_sym: dict[str, float] = defaultdict(float)
    for r in book_unique:
        sym = str(r.get("symbol") or "").upper()
        if sym:
            realized_by_sym[sym] += float(r.get("amount") or 0.0)

    _, unalloc_rows, unalloc_other = split_unallocated(wallet_unique)
    inc = (ledger or {}).get("exchange_income") if isinstance(ledger, dict) else {}
    inc = inc if isinstance(inc, dict) else {}
    transfer = float(inc.get("transfer") or 0.0)
    unallocated = {
        "transfer_not_strategy_pnl": transfer,
        "untyped_or_no_symbol_usd": unalloc_other,
        "rows": [
            {
                "income_type": r.get("income_type"),
                "amount": r.get("amount"),
                "symbol": r.get("symbol"),
                "class": classify_income_type(str(r.get("income_type") or "")),
            }
            for r in unalloc_rows[:50]
        ],
    }

    fees = _fee_maps(ledger)
    local_summary = _local_trades_summary(trades, start_ms, end_ms)
    wallet_block = (ledger or {}).get("wallet") if isinstance(ledger, dict) else {}
    wallet_block = wallet_block if isinstance(wallet_block, dict) else {}
    recon = (ledger or {}).get("recon") if isinstance(ledger, dict) else {}
    recon = recon if isinstance(recon, dict) else {}
    upnl_delta = wallet_block.get("upnl_delta")
    try:
        upnl_delta_f = float(upnl_delta) if upnl_delta is not None else None
    except (TypeError, ValueError):
        upnl_delta_f = None

    wallet_delta = recon.get("wallet_delta", wallet_block.get("wallet_delta"))
    income_total = recon.get("income_total", inc.get("total_income"))
    residual = recon.get("residual_wallet_minus_income")
    try:
        residual_f = float(residual) if residual is not None else (
            None
            if wallet_delta is None or income_total is None
            else float(wallet_delta) - float(income_total)
        )
    except (TypeError, ValueError):
        residual_f = None
    aligned = bool(recon.get("aligned")) if recon else (
        residual_f is not None and abs(residual_f) < 1.0
    )
    net_complete = bool(aligned and upnl_delta_f is not None and universe.n_members > 0)

    symbols_out: list[dict[str, Any]] = []
    members = list(universe.members)
    extra = (set(realized_by_sym) | set(fees.keys())) - set(members)
    all_syms = members + sorted(extra)
    profit_usd = 0.0
    loss_usd = 0.0
    unknown_symbol_rows = int(local_summary.get("n_pnl_unknown") or 0)

    for sym in all_syms:
        meta = universe.by_symbol.get(sym, {})
        role = str(meta.get("role") or SymbolRole.TRADE.value)
        in_registry = sym in universe.by_symbol
        realized_gross = float(realized_by_sym.get(sym, 0.0))
        commission = float(fees.get(sym, {}).get("commission_usd", 0.0))
        funding = float(fees.get(sym, {}).get("funding_usd", 0.0))
        rebate = float(fees.get(sym, {}).get("rebate_usd", 0.0))
        period_realized_net = realized_gross + commission + funding + rebate
        period_total = period_total_usd(
            realized_net=period_realized_net,
            upnl_start=0.0 if upnl_delta_f is not None else None,
            upnl_end=upnl_delta_f if upnl_delta_f is not None else None,
        )
        # Per-symbol upnl is not in the day ledger; only account-level delta is known.
        symbol_upnl_delta = None
        local_map = local_summary.get("by_symbol_pnl_usd") or {}
        local_pnl = float(local_map.get(sym, 0.0)) if sym in local_map else None
        risk = None
        r_mult = pnl_r(pnl_usd=period_realized_net if in_registry else None, initial_risk_usd=risk)

        reconcile = ReconcileStatus.UNKNOWN.value
        if not in_registry:
            reconcile = ReconcileStatus.HOLD.value
        elif role == SymbolRole.OBSERVER.value:
            reconcile = ReconcileStatus.HOLD.value
        elif sym in realized_by_sym and local_pnl is not None:
            reconcile = (
                ReconcileStatus.MATCHED.value
                if abs(local_pnl - realized_gross) < 0.05
                else ReconcileStatus.MISMATCH.value
            )
        elif sym in realized_by_sym:
            reconcile = ReconcileStatus.EXCHANGE_ONLY.value
        elif local_pnl is not None:
            reconcile = ReconcileStatus.LOCAL_ONLY.value

        if realized_gross > 0:
            profit_usd += realized_gross
        elif realized_gross < 0:
            loss_usd += realized_gross

        notes: list[str] = []
        if role == SymbolRole.OBSERVER.value:
            notes.append("no_strategy_trades_expected")
        if not in_registry:
            notes.append("not_in_universe_registry")
        if r_mult == UNKNOWN:
            notes.append("pnl_r_unknown_missing_initial_risk")

        display_hint = None
        if role == SymbolRole.OBSERVER.value and realized_gross == 0.0 and local_pnl is None:
            display_hint = "absence_not_zero_pnl"

        symbols_out.append(
            {
                "symbol": sym,
                "role": role,
                "in_registry": in_registry,
                "period_realized_gross_usd": realized_gross,
                "commission_usd": commission,
                "funding_usd": funding,
                "rebate_usd": rebate,
                "period_realized_net_usd": period_realized_net,
                "period_upnl_delta_usd": symbol_upnl_delta,
                "period_total_usd": None if symbol_upnl_delta is None else period_total,
                "account_upnl_delta_usd_shared": upnl_delta_f,
                "cumulative_usd": None,
                "reconcile_status": reconcile,
                "local_trades_pnl_usd": local_pnl,
                "contribution_net_usd": realized_gross,
                "contribution_profit_usd": realized_gross if realized_gross > 0 else 0.0,
                "contribution_loss_usd": realized_gross if realized_gross < 0 else 0.0,
                "pnl_r": r_mult,
                "notes": notes,
                "display_hint": display_hint,
                "quality": "PARTIAL" if not net_complete else "OK",
            }
        )

    account_period_total = period_total_usd(
        realized_net=float(inc.get("realized_pnl") or 0.0)
        + float(inc.get("commission") or 0.0)
        + float(inc.get("funding") or 0.0),
        upnl_start=0.0 if upnl_delta_f is not None else None,
        upnl_end=upnl_delta_f,
    )

    payload = research_output_envelope(
        schema="profit_ledger_snapshot_v1",
        run_id=run_id or f"profit_{day or 'unknown'}",
        account_scope=account_scope,
        execution_model_version="exchange_income_v1",
        research_day=day,
        window_ms={"start": start_ms, "end": end_ms},
        generated_at_utc=datetime.now(timezone.utc).isoformat(),
        net_complete=net_complete,
        net_complete_label="完整净收益" if net_complete else "已知分项（账户对账未闭合，不得称为完整净收益）",
        provenance=provenance_block(),
        coverage={
            "interval": {"day": day, "start_ms": start_ms, "end_ms": end_ms, "tz": (ledger or {}).get("tz")},
            "raw_row_count": raw_count,
            "deduped_row_count": len(book_unique),
            "unknown_row_count": unknown_symbol_rows,
            "duplicate_dropped_book": book_dropped,
            "duplicate_dropped_wallet": wallet_dropped,
            "unallocated_usd": round(transfer + unalloc_other, 8),
        },
        account_reconcile={
            "wallet_delta": wallet_delta,
            "income_total": income_total,
            "delta": residual_f,
            "aligned": aligned,
            "upnl_delta": upnl_delta_f,
            "period_total_usd_account": account_period_total,
            "note": "期间总损益 = 期间已实现净收益 + 期末未实现 − 期初未实现；未实现目前仅有账户级 upnl_delta。",
        },
        sources_used={
            "realized_gross": IncomeSourceKind.EXCHANGE_TRADE_BOOK.value,
            "fees": IncomeSourceKind.WALLET_DAY_LEDGER.value,
            "local_check": IncomeSourceKind.LOCAL_TRADES_JSONL.value,
        },
        dedupe={
            "book_rows_in_window": len(book_unique),
            "wallet_realized_keys": len(wallet_unique),
            "overlap_keys": len(overlap),
            "rule": "never_add_book_and_wallet_realized",
        },
        unallocated=unallocated,
        local_trades_summary=local_summary,
        portfolio_contributions={
            "profit_contribution_usd": profit_usd,
            "loss_contribution_usd": loss_usd,
            "net_realized_gross_usd": profit_usd + loss_usd,
            "share_percent_forbidden": True,
        },
        maps_status={
            "btc_resonance": NOT_COMPUTED,
            "volume_push": NOT_COMPUTED,
            "vp_response": NOT_COMPUTED,
        },
        universe_version=universe.universe_version,
        universe_size=universe.n_members,
        symbols=symbols_out,
        input_paths_read_only={
            "state_dir": str(state_dir),
            "wallet_day_ledger": str(state_dir / "wallet_day_ledger.json"),
            "exchange_trade_book": str(state_dir / "exchange_trade_book.jsonl"),
            "trades_jsonl": str(state_dir / "trades.jsonl"),
        },
    )
    raw = json.dumps({k: v for k, v in payload.items() if k != "input_hash"}, sort_keys=True, ensure_ascii=False)
    payload["input_hash"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return payload
