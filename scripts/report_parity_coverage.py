import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


DEFAULT_STATE_PATH = ROOT / "state_live" / "state.json"


def _parse_iso_utc(s: str) -> float:
    t = str(s).strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    return datetime.fromisoformat(t).timestamp()


def _is_exchange_truth(signal_type: str) -> bool:
    st = str(signal_type or "").upper().strip()
    return st in {"V5_HIST_SYNC", "V5_SYNC_TRADE_MATCH", "V5_SYNC_ORDER_MATCH"}


def main() -> None:
    ap = argparse.ArgumentParser(description="Parity coverage report: linked_rate and invalid_for_parity breakdown")
    ap.add_argument("--window-start-utc", type=str, required=True)
    ap.add_argument("--window-end-utc", type=str, required=True)
    ap.add_argument("--state", type=str, default=str(DEFAULT_STATE_PATH))
    ap.add_argument("--include-non-exchange", action="store_true", help="Include non exchange-truth trades in totals")
    ap.add_argument("--out", type=str, default="")
    args = ap.parse_args()

    window_start = _parse_iso_utc(args.window_start_utc)
    window_end = _parse_iso_utc(args.window_end_utc)
    if window_end <= window_start:
        raise SystemExit("window-end 必须晚于 window-start")

    state_path = Path(str(args.state)).resolve()
    state: dict[str, Any] = {}
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))

    trades_all = list(state.get("trades") or [])
    trades_in = []
    for t in trades_all:
        try:
            closed_at = float(t.get("closed_at") or 0.0)
        except (TypeError, ValueError):
            continue
        if not (window_start <= closed_at < window_end):
            continue
        if (not bool(args.include_non_exchange)) and (not _is_exchange_truth(t.get("signal_type") or "")):
            continue
        trades_in.append(t)

    invalid_reasons = Counter()
    linked = 0
    strict = 0
    invalid = 0

    for t in trades_in:
        signal_id = str(t.get("signal_id") or "").strip()
        lifecycle_id = str(t.get("position_lifecycle_id") or "").strip()
        open_coid = str(t.get("open_client_order_id") or "").strip()
        close_coid = str(t.get("close_client_order_id") or "").strip()
        missing: list[str] = []
        if not signal_id:
            missing.append("signal_id")
        if not lifecycle_id:
            missing.append("position_lifecycle_id")
        if not open_coid:
            missing.append("open_client_order_id")
        if not close_coid:
            missing.append("close_client_order_id")
        if float(t.get("open_fill_ts") or 0.0) <= 0 or float(t.get("open_fill_price") or 0.0) <= 0 or float(t.get("open_fill_qty") or 0.0) <= 0:
            missing.append("open_fill")
        if float(t.get("close_fill_ts") or 0.0) <= 0 or float(t.get("close_fill_price") or 0.0) <= 0 or float(t.get("close_fill_qty") or 0.0) <= 0:
            missing.append("close_fill")
        is_invalid_flag = bool(t.get("invalid_for_parity") or False)
        reason_flag = str(t.get("invalid_reason") or "").strip()
        is_invalid = bool(is_invalid_flag or missing)
        reason = reason_flag or ("missing:" + ",".join(missing)) if missing else "(empty)"
        if is_invalid:
            invalid += 1
            invalid_reasons[reason[:120]] += 1
        is_linked = bool(signal_id and lifecycle_id and open_coid and close_coid)
        if is_linked:
            linked += 1
        if is_linked and (not is_invalid):
            strict += 1

    total = len(trades_in)
    linked_rate = (linked / total * 100.0) if total > 0 else 0.0
    strict_rate = (strict / total * 100.0) if total > 0 else 0.0
    invalid_rate = (invalid / total * 100.0) if total > 0 else 0.0

    report = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "state_path": str(state_path),
        "window_start_utc": datetime.fromtimestamp(window_start, tz=timezone.utc).isoformat(),
        "window_end_utc": datetime.fromtimestamp(window_end, tz=timezone.utc).isoformat(),
        "scope": "all_trades_in_window" if bool(args.include_non_exchange) else "exchange_truth_only",
        "summary": {
            "trades": total,
            "linked_trades": linked,
            "linked_rate_pct": round(linked_rate, 4),
            "strict_trades": strict,
            "strict_rate_pct": round(strict_rate, 4),
            "invalid_trades": invalid,
            "invalid_rate_pct": round(invalid_rate, 4),
        },
        "top_invalid_reasons": invalid_reasons.most_common(20),
    }

    out_path = Path(str(args.out).strip() or "")
    if not str(out_path):
        stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
        out_path = ROOT / "docs" / "baselines" / f"parity_coverage_{stamp}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}", flush=True)
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
