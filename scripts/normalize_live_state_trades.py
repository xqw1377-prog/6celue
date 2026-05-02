from __future__ import annotations

import argparse
import json
import shutil
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

EXCHANGE_PRIORITY = {
    "V5_SYNC_TRADE_MATCH": 6,
    "V5_SYNC_ORDER_MATCH": 5,
    "V5_HIST_SYNC": 4,
    "EVENT_EXECUTOR": 3,
    "V5_REVERSE": 2,
    "V5": 1,
}


def _stype(t: dict[str, Any]) -> str:
    return str(t.get("signal_type") or "").upper().strip()


def _priority(t: dict[str, Any]) -> tuple[int, float]:
    st = _stype(t)
    # Prefer exchange-truth record, then richer record with order/client IDs.
    oid = int(t.get("order_id") or t.get("orderId") or 0)
    coid = str(t.get("client_order_id") or t.get("clientOrderId") or "").strip()
    return (
        EXCHANGE_PRIORITY.get(st, 0) * 10 + (1 if oid > 0 else 0) + (1 if coid else 0),
        float(t.get("closed_at") or 0.0),
    )


def _same_trade_loose(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if str(a.get("symbol") or "").upper() != str(b.get("symbol") or "").upper():
        return False
    ca = float(a.get("closed_at") or 0.0)
    cb = float(b.get("closed_at") or 0.0)
    if abs(ca - cb) > 6.0:
        return False
    qa = abs(float(a.get("quantity") or 0.0))
    qb = abs(float(b.get("quantity") or 0.0))
    if qa > 0 and qb > 0 and abs(qa - qb) > max(1e-9, qa * 0.08):
        return False
    # PnL sign should generally agree for same close.
    pa = float(a.get("pnl_usd") or 0.0)
    pb = float(b.get("pnl_usd") or 0.0)
    if pa != 0.0 and pb != 0.0 and (pa > 0) != (pb > 0):
        return False
    return True


def normalize_trades(trades: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    out: list[dict[str, Any]] = []
    stats = Counter()

    # 1) Strong-key dedup by (symbol, order_id) or (symbol, client_order_id)
    by_order: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    by_coid: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    remainder: list[dict[str, Any]] = []

    for t in trades:
        sym = str(t.get("symbol") or "").upper()
        oid = int(t.get("order_id") or t.get("orderId") or 0)
        coid = str(t.get("client_order_id") or t.get("clientOrderId") or "").strip()
        if sym and oid > 0:
            by_order[(sym, oid)].append(t)
        elif sym and coid:
            by_coid[(sym, coid)].append(t)
        else:
            remainder.append(t)

    for _, grp in by_order.items():
        if len(grp) > 1:
            stats["merged_by_order"] += len(grp) - 1
        out.append(max(grp, key=_priority))

    for _, grp in by_coid.items():
        if len(grp) > 1:
            stats["merged_by_coid"] += len(grp) - 1
        out.append(max(grp, key=_priority))

    # 2) Loose near-time merge (mostly V5 + HIST dual writes)
    rem_sorted = sorted(remainder, key=lambda t: (str(t.get("symbol") or "").upper(), float(t.get("closed_at") or 0.0)))
    i = 0
    n = len(rem_sorted)
    while i < n:
        base = rem_sorted[i]
        grp = [base]
        j = i + 1
        while j < n and _same_trade_loose(base, rem_sorted[j]):
            grp.append(rem_sorted[j])
            j += 1
        if len(grp) > 1:
            stats["merged_loose_window"] += len(grp) - 1
        out.append(max(grp, key=_priority))
        i = j

    out.sort(key=lambda t: float(t.get("closed_at") or 0.0))
    stats["input_rows"] = len(trades)
    stats["output_rows"] = len(out)
    stats["removed_rows"] = len(trades) - len(out)
    return out, dict(stats)


def main() -> None:
    ap = argparse.ArgumentParser(description="Normalize state_live trades: dedup V5/HIST/SYNC duplicates.")
    ap.add_argument("--state", type=str, default="state_live/state.json")
    ap.add_argument("--apply", action="store_true", help="Write changes back to state.json")
    ap.add_argument("--backup", action="store_true", help="Create timestamped backup before --apply")
    args = ap.parse_args()

    state_path = Path(args.state).resolve()
    data = json.loads(state_path.read_text(encoding="utf-8"))
    trades = list(data.get("trades") or [])
    new_trades, stats = normalize_trades(trades)

    st_count = Counter(_stype(t) for t in trades)
    st_new = Counter(_stype(t) for t in new_trades)
    report = {
        "state_path": str(state_path),
        "stats": stats,
        "before_signal_types": st_count.most_common(10),
        "after_signal_types": st_new.most_common(10),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))

    if args.apply:
        if args.backup:
            stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
            bak = state_path.with_name(f"{state_path.stem}.backup_{stamp}{state_path.suffix}")
            shutil.copy2(state_path, bak)
            print(f"backup: {bak}")
        data["trades"] = new_trades
        state_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        print(f"wrote: {state_path}")


if __name__ == "__main__":
    main()
