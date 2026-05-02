import argparse
import json
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
STATE_PATH = ROOT / "state_live" / "state.json"


def _load_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {}
    return json.loads(STATE_PATH.read_text(encoding="utf-8"))

def _parse_local_dt(s: str) -> float:
    raw = str(s or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            dt = datetime.strptime(raw, fmt)
            return float(time.mktime(dt.timetuple()))
        except Exception:
            pass
    try:
        return float(raw)
    except Exception:
        return 0.0


def _is_exchange_truth(signal_type: str) -> bool:
    st = str(signal_type or "").upper().strip()
    return st in {
        "V5_HIST_SYNC",
        "V5_SYNC_TRADE_MATCH",
        "V5_SYNC_ORDER_MATCH",
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Attribute exchange truth trades to executed V5 signals")
    ap.add_argument("--hours", type=float, default=24.0)
    ap.add_argument("--start", type=str, default="", help="Local start time, e.g. 2026-04-24 18:21:14 (overrides --hours)")
    ap.add_argument("--end", type=str, default="", help="Local end time, e.g. 2026-04-24 21:21:14 (optional, overrides window end)")
    ap.add_argument("--lookback-hours", type=float, default=72.0, help="Executed signal lookback window to link trades closed in window")
    ap.add_argument("--symbols", type=str, default="", help="Comma-separated symbols filter (optional)")
    ap.add_argument("--out", type=str, default="", help="Write json path (default: docs/baselines/attribution_24h_*.json)")
    args = ap.parse_args()

    now = time.time()
    w0 = now - float(args.hours) * 3600.0
    w1 = now
    if str(args.start).strip():
        ts0 = _parse_local_dt(args.start)
        if ts0 > 0:
            w0 = ts0
            if str(args.end).strip():
                ts1 = _parse_local_dt(args.end)
                if ts1 > ts0:
                    w1 = ts1
            else:
                w1 = now

    sym_filter: set[str] | None = None
    if str(args.symbols).strip():
        sym_filter = {s.strip().upper() for s in str(args.symbols).split(",") if s.strip()}
        if not sym_filter:
            sym_filter = None

    state = _load_state()

    lookback_s = max(0.0, float(args.lookback_hours)) * 3600.0
    exec_w0 = w0 - lookback_s
    executed: dict[str, dict[str, Any]] = {}
    for s in (state.get("signals") or []):
        ts = float(s.get("timestamp") or 0.0)
        if not (exec_w0 <= ts < w1):
            continue
        if str(s.get("signal_type") or "").upper() != "V5":
            continue
        if str(s.get("action") or "").lower() != "executed":
            continue
        sym = str(s.get("symbol") or "").upper()
        if sym_filter is not None and sym not in sym_filter:
            continue
        coid = str(s.get("client_order_id") or "").strip()
        if not sym or not coid:
            continue
        executed[coid] = {"symbol": sym, "timestamp": ts, "side": str(s.get("side") or ""), "order_id": int(s.get("order_id") or 0)}

    ex_trades = []
    linked = []
    unlinked = []
    by_sym = defaultdict(lambda: {"linked": 0, "unlinked": 0, "linked_tp": 0, "linked_sl": 0, "unlinked_tp": 0, "unlinked_sl": 0})

    for t in (state.get("trades") or []):
        closed_at = float(t.get("closed_at") or 0.0)
        if not (w0 <= closed_at < w1):
            continue
        sym = str(t.get("symbol") or "").upper()
        if sym_filter is not None and sym not in sym_filter:
            continue
        if not _is_exchange_truth(str(t.get("signal_type") or "")):
            continue
        outc = str(t.get("outcome") or "").lower()
        open_ref = str(t.get("open_client_order_id") or "").strip()
        item = {
            "symbol": sym,
            "closed_at": closed_at,
            "outcome": outc,
            "pnl_usd": float(t.get("pnl_usd") or 0.0),
            "order_id": int(t.get("order_id") or 0),
            "client_order_id": str(t.get("client_order_id") or ""),
            "open_client_order_id": open_ref,
        }
        ex_trades.append(item)
        if open_ref and open_ref in executed:
            sig = executed[open_ref]
            linked.append({**item, "signal": sig})
            by_sym[sym]["linked"] += 1
            by_sym[sym]["linked_tp" if outc == "tp" else "linked_sl"] += 1
        else:
            unlinked.append(item)
            by_sym[sym]["unlinked"] += 1
            by_sym[sym]["unlinked_tp" if outc == "tp" else "unlinked_sl"] += 1

    def _wr(tp: int, total: int) -> float:
        return round(tp / total * 100.0, 2) if total > 0 else 0.0

    per_symbol = []
    for sym, d in sorted(by_sym.items()):
        per_symbol.append(
            {
                "symbol": sym,
                "linked": int(d["linked"]),
                "linked_wr": _wr(int(d["linked_tp"]), int(d["linked"])),
                "unlinked": int(d["unlinked"]),
                "unlinked_wr": _wr(int(d["unlinked_tp"]), int(d["unlinked"])),
            }
        )

    stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_path = Path(str(args.out).strip() or f"docs/baselines/attribution_24h_{stamp}.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "window_hours": float(args.hours),
        "window_start_utc": datetime.fromtimestamp(w0, tz=timezone.utc).isoformat(),
        "window_end_utc": datetime.fromtimestamp(w1, tz=timezone.utc).isoformat(),
        "summary": {
            "executed_signals_with_client_order_id": len(executed),
            "exchange_trades": len(ex_trades),
            "linked_exchange_trades": len(linked),
            "unlinked_exchange_trades": len(unlinked),
        },
        "per_symbol": per_symbol,
        "linked_sample": linked[:20],
        "unlinked_sample": unlinked[:20],
    }
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}", flush=True)
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
