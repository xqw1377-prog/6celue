import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATE_PATH = ROOT / "state_live" / "state.json"


def _parse_iso_utc(s: str) -> float:
    t = str(s).strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    return datetime.fromisoformat(t).timestamp()


def _is_exchange_truth(signal_type: str) -> bool:
    st = str(signal_type or "").upper().strip()
    return st in {"V5_HIST_SYNC", "V5_SYNC_TRADE_MATCH", "V5_SYNC_ORDER_MATCH"}


def _norm_side(s: str) -> str:
    x = str(s or "").upper().strip()
    if x in {"BUY", "LONG"}:
        return "LONG"
    if x in {"SELL", "SHORT"}:
        return "SHORT"
    return x


def _missing_keys(t: dict[str, Any]) -> list[str]:
    missing: list[str] = []
    if not str(t.get("signal_id") or "").strip():
        missing.append("signal_id")
    if not str(t.get("position_lifecycle_id") or "").strip():
        missing.append("position_lifecycle_id")
    if not str(t.get("open_client_order_id") or "").strip():
        missing.append("open_client_order_id")
    if not str(t.get("close_client_order_id") or "").strip():
        missing.append("close_client_order_id")
    if float(t.get("open_fill_ts") or 0.0) <= 0:
        missing.append("open_fill_ts")
    if float(t.get("close_fill_ts") or 0.0) <= 0:
        missing.append("close_fill_ts")
    if not _norm_side(t.get("side") or ""):
        missing.append("side")
    if not str(t.get("outcome") or "").strip():
        missing.append("outcome")
    return missing


def main() -> None:
    ap = argparse.ArgumentParser(description="Strict linked parity report (exchange truth only)")
    ap.add_argument("--window-start-utc", type=str, required=True)
    ap.add_argument("--window-end-utc", type=str, required=True)
    ap.add_argument("--state", type=str, default=str(DEFAULT_STATE_PATH))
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
    ex_trades = []
    for t in trades_all:
        try:
            closed_at = float(t.get("closed_at") or 0.0)
        except (TypeError, ValueError):
            continue
        if not (window_start <= closed_at < window_end):
            continue
        if not _is_exchange_truth(t.get("signal_type") or ""):
            continue
        ex_trades.append(t)

    by_lifecycle: dict[str, list[dict[str, Any]]] = defaultdict(list)
    dup_lifecycle = 0
    invalid = 0
    missing_counter = Counter()

    strict_rows: list[dict[str, Any]] = []
    for t in sorted(ex_trades, key=lambda x: float(x.get("closed_at") or 0.0)):
        lifecycle_id = str(t.get("position_lifecycle_id") or "").strip()
        missing = _missing_keys(t)
        if missing:
            invalid += 1
            for k in missing:
                missing_counter[k] += 1
            continue
        if bool(t.get("invalid_for_parity") or False):
            invalid += 1
            continue
        by_lifecycle[lifecycle_id].append(t)
        strict_rows.append(
            {
                "symbol": str(t.get("symbol") or "").upper().strip(),
                "position_lifecycle_id": lifecycle_id,
                "signal_id": str(t.get("signal_id") or "").strip(),
                "open_client_order_id": str(t.get("open_client_order_id") or "").strip(),
                "close_client_order_id": str(t.get("close_client_order_id") or "").strip(),
                "side": _norm_side(t.get("side") or ""),
                "open_fill_ts": float(t.get("open_fill_ts") or 0.0),
                "close_fill_ts": float(t.get("close_fill_ts") or 0.0),
                "outcome": str(t.get("outcome") or "").lower().strip(),
                "signal_type": str(t.get("signal_type") or "").upper().strip(),
            }
        )

    for lid, grp in by_lifecycle.items():
        if not lid:
            continue
        if len(grp) > 1:
            dup_lifecycle += len(grp)

    report = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "state_path": str(state_path),
        "window_start_utc": datetime.fromtimestamp(window_start, tz=timezone.utc).isoformat(),
        "window_end_utc": datetime.fromtimestamp(window_end, tz=timezone.utc).isoformat(),
        "summary": {
            "exchange_truth_trades": len(ex_trades),
            "strict_linked_trades": len(strict_rows),
            "strict_linked_rate_pct": round((len(strict_rows) / len(ex_trades) * 100.0) if ex_trades else 0.0, 4),
            "invalid_or_missing_trades": int(invalid),
            "duplicate_lifecycle_rows": int(dup_lifecycle),
        },
        "missing_key_counts": missing_counter.most_common(),
        "rows": strict_rows,
    }

    out_path = Path(str(args.out).strip() or "")
    if not str(out_path):
        stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
        out_path = ROOT / "docs" / "baselines" / f"strict_linked_parity_{stamp}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}", flush=True)
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
