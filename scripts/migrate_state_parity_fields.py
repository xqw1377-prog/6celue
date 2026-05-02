import argparse
import json
import shutil
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _parse_iso_utc(s: str) -> float:
    t = str(s).strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    return datetime.fromisoformat(t).timestamp()


def _is_exchange_truth(signal_type: str) -> bool:
    st = str(signal_type or "").upper().strip()
    return st in {"V5_HIST_SYNC", "V5_SYNC_TRADE_MATCH", "V5_SYNC_ORDER_MATCH"}


def _build_executed_signals_by_symbol(signals: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in signals:
        if str(s.get("signal_type") or "").upper().strip() != "V5":
            continue
        if str(s.get("action") or "").lower().strip() != "executed":
            continue
        sym = str(s.get("symbol") or "").upper().strip()
        if not sym:
            continue
        out[sym].append(s)
    for sym in out:
        out[sym].sort(key=lambda x: float(x.get("timestamp") or 0.0))
    return dict(out)


def _recompute_invalid_fields(t: dict[str, Any]) -> tuple[bool, str]:
    missing: list[str] = []
    if not str(t.get("signal_id") or "").strip():
        missing.append("signal_id")
    if not str(t.get("position_lifecycle_id") or "").strip():
        missing.append("position_lifecycle_id")
    if not str(t.get("open_client_order_id") or "").strip():
        missing.append("open_client_order_id")
    if not str(t.get("close_client_order_id") or "").strip():
        missing.append("close_client_order_id")
    if float(t.get("open_fill_ts") or 0.0) <= 0 or float(t.get("open_fill_price") or 0.0) <= 0 or float(t.get("open_fill_qty") or 0.0) <= 0:
        missing.append("open_fill")
    if float(t.get("close_fill_ts") or 0.0) <= 0 or float(t.get("close_fill_price") or 0.0) <= 0 or float(t.get("close_fill_qty") or 0.0) <= 0:
        missing.append("close_fill")
    if missing:
        return True, "missing:" + ",".join(missing)
    return False, ""


def main() -> None:
    ap = argparse.ArgumentParser(description="Migrate state.json parity fields for strict linked reconciliation")
    ap.add_argument("--state", type=str, default="state_live/state.json")
    ap.add_argument("--window-start-utc", type=str, default="")
    ap.add_argument("--window-end-utc", type=str, default="")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--backup", action="store_true")
    ap.add_argument("--match-lookback-seconds", type=float, default=72 * 3600.0)
    args = ap.parse_args()

    state_path = Path(args.state).resolve()
    data: dict[str, Any] = json.loads(state_path.read_text(encoding="utf-8"))
    trades: list[dict[str, Any]] = list(data.get("trades") or [])
    signals: list[dict[str, Any]] = list(data.get("signals") or [])

    window_start = 0.0
    window_end = 0.0
    if str(args.window_start_utc).strip() and str(args.window_end_utc).strip():
        window_start = _parse_iso_utc(args.window_start_utc)
        window_end = _parse_iso_utc(args.window_end_utc)
        if window_end <= window_start:
            raise SystemExit("window-end 必须晚于 window-start")

    executed_by_symbol = _build_executed_signals_by_symbol(signals)
    used_open_ids: dict[str, set[str]] = defaultdict(set)

    changed = 0
    for t in trades:
        try:
            closed_at = float(t.get("closed_at") or 0.0)
        except (TypeError, ValueError):
            continue
        if window_end > window_start:
            if not (window_start <= closed_at < window_end):
                continue

        if not _is_exchange_truth(t.get("signal_type") or ""):
            continue

        before = json.dumps(
            {
                "signal_id": t.get("signal_id"),
                "position_lifecycle_id": t.get("position_lifecycle_id"),
                "client_order_id": t.get("client_order_id"),
                "open_client_order_id": t.get("open_client_order_id"),
                "close_client_order_id": t.get("close_client_order_id"),
                "open_fill_ts": t.get("open_fill_ts"),
                "open_fill_price": t.get("open_fill_price"),
                "open_fill_qty": t.get("open_fill_qty"),
                "close_fill_ts": t.get("close_fill_ts"),
                "close_fill_price": t.get("close_fill_price"),
                "close_fill_qty": t.get("close_fill_qty"),
                "invalid_for_parity": t.get("invalid_for_parity"),
                "invalid_reason": t.get("invalid_reason"),
            },
            ensure_ascii=False,
            sort_keys=True,
        )

        sym = str(t.get("symbol") or "").upper().strip()
        if not sym:
            continue

        if not str(t.get("close_client_order_id") or "").strip():
            coid = str(t.get("client_order_id") or "").strip()
            if coid:
                t["close_client_order_id"] = coid

        if not str(t.get("signal_id") or "").strip():
            sid = str(t.get("client_order_id") or "").strip() or f"migrated_{sym}_{int(closed_at * 1000)}"
            t["signal_id"] = sid

        open_coid = str(t.get("open_client_order_id") or "").strip()
        if not open_coid:
            cands = executed_by_symbol.get(sym) or []
            best = None
            best_ts = 0.0
            lookback = float(args.match_lookback_seconds or 0.0)
            for s in reversed(cands):
                ts = float(s.get("timestamp") or 0.0)
                if ts <= 0:
                    continue
                if ts > closed_at + 1.0:
                    continue
                if lookback > 0 and ts < closed_at - lookback:
                    break
                coid = str(s.get("client_order_id") or "").strip()
                if not coid:
                    continue
                if coid in used_open_ids[sym]:
                    continue
                best = s
                best_ts = ts
                break
            if best is not None:
                open_coid = str(best.get("client_order_id") or "").strip()
                if open_coid:
                    t["open_client_order_id"] = open_coid
                    used_open_ids[sym].add(open_coid)
                    if best_ts > 0 and float(t.get("opened_at") or 0.0) <= 0:
                        t["opened_at"] = best_ts
                    if float(t.get("open_fill_ts") or 0.0) <= 0 and best_ts > 0:
                        t["open_fill_ts"] = best_ts
                    if float(t.get("open_fill_price") or 0.0) <= 0:
                        t["open_fill_price"] = float(best.get("entry_price") or 0.0)

        if not str(t.get("position_lifecycle_id") or "").strip():
            if str(t.get("open_client_order_id") or "").strip():
                t["position_lifecycle_id"] = str(t.get("open_client_order_id") or "")

        qty = abs(float(t.get("quantity") or 0.0))
        if float(t.get("open_fill_qty") or 0.0) <= 0 and qty > 0:
            t["open_fill_qty"] = qty
        if float(t.get("close_fill_qty") or 0.0) <= 0 and qty > 0:
            t["close_fill_qty"] = qty

        if float(t.get("open_fill_ts") or 0.0) <= 0 and float(t.get("opened_at") or 0.0) > 0:
            t["open_fill_ts"] = float(t.get("opened_at") or 0.0)
        if float(t.get("open_fill_price") or 0.0) <= 0 and float(t.get("entry_price") or 0.0) > 0:
            t["open_fill_price"] = float(t.get("entry_price") or 0.0)

        if float(t.get("close_fill_ts") or 0.0) <= 0 and float(t.get("closed_at") or 0.0) > 0:
            t["close_fill_ts"] = float(t.get("closed_at") or 0.0)
        if float(t.get("close_fill_price") or 0.0) <= 0 and float(t.get("exit_price") or 0.0) > 0:
            t["close_fill_price"] = float(t.get("exit_price") or 0.0)

        invalid, reason = _recompute_invalid_fields(t)
        t["invalid_for_parity"] = bool(invalid)
        t["invalid_reason"] = str(reason or "")

        after = json.dumps(
            {
                "signal_id": t.get("signal_id"),
                "position_lifecycle_id": t.get("position_lifecycle_id"),
                "client_order_id": t.get("client_order_id"),
                "open_client_order_id": t.get("open_client_order_id"),
                "close_client_order_id": t.get("close_client_order_id"),
                "open_fill_ts": t.get("open_fill_ts"),
                "open_fill_price": t.get("open_fill_price"),
                "open_fill_qty": t.get("open_fill_qty"),
                "close_fill_ts": t.get("close_fill_ts"),
                "close_fill_price": t.get("close_fill_price"),
                "close_fill_qty": t.get("close_fill_qty"),
                "invalid_for_parity": t.get("invalid_for_parity"),
                "invalid_reason": t.get("invalid_reason"),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        if after != before:
            changed += 1

    report = {
        "state_path": str(state_path),
        "changed_trades": int(changed),
        "window_start_utc": args.window_start_utc or "",
        "window_end_utc": args.window_end_utc or "",
    }
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)

    if args.apply:
        if args.backup:
            stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
            bak = state_path.with_name(f"{state_path.stem}.backup_{stamp}{state_path.suffix}")
            shutil.copy2(state_path, bak)
            print(f"backup: {bak}", flush=True)
        data["trades"] = trades
        state_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        print(f"wrote: {state_path}", flush=True)


if __name__ == "__main__":
    main()
