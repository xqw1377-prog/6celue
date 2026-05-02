import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.compare_live_vs_offline_last24h import (  # noqa: E402
    LiveAgg,
    OfflineAgg,
    _collect_live,
    _collect_offline,
)


def _state_path() -> Path:
    raw = (os.environ.get("V5_STATE_DIR") or os.environ.get("STATE_DIR") or "").strip()
    if raw:
        p = Path(raw)
        if p.is_dir():
            return p / "state.json"
        if p.name.lower() == "state.json":
            return p
    return ROOT / "state_live" / "state.json"


def _load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _parse_local_dt(s: str) -> float:
    s = str(s or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            dt = datetime.strptime(s, fmt)
            return float(time.mktime(dt.timetuple()))
        except Exception:
            pass
    try:
        return float(s)
    except Exception:
        return 0.0


def _symbol_to_coin(sym: str) -> str:
    s = str(sym or "").upper().strip()
    if s.endswith("USDT"):
        s = s[: -len("USDT")]
    return s


def _build_report(
    *,
    state: dict[str, Any],
    symbols: list[str],
    window_start: float,
    window_end: float,
    warmup_days: int,
) -> dict[str, Any]:
    os.environ["OFFLINE_WARMUP_DAYS"] = str(int(warmup_days))
    live = _collect_live(state, window_start=window_start, window_end=window_end)
    live = {s: live.get(s, LiveAgg(symbol=s)) for s in symbols}

    coins = sorted({_symbol_to_coin(s) for s in symbols if _symbol_to_coin(s)})
    offline: dict[str, OfflineAgg] = {}
    start_ms = int(window_start * 1000)
    end_ms = int(window_end * 1000)
    if coins:
        offline = _collect_offline(coins, start_ms=start_ms, end_ms=end_ms)

    rows: list[dict[str, Any]] = []
    for sym in symbols:
        coin = _symbol_to_coin(sym)
        l = live.get(sym) or LiveAgg(symbol=sym)
        o = offline.get(coin) if offline else None
        rows.append(
            {
                "symbol": sym,
                "coin": coin,
                "live": {
                    "exchange_trades": l.ex_trades,
                    "exchange_wr": round(l.ex_win_rate() * 100.0, 2),
                    "exchange_pnl_usd": round(l.ex_pnl_usd, 2),
                    "v5_trades": l.v5_trades,
                    "v5_wr": round(l.v5_win_rate() * 100.0, 2),
                    "executed_signals": l.executed_signals,
                    "rejected_signals": l.rejected_signals,
                    "filtered_signals": l.filtered_signals,
                    "pending_signals": l.pending_signals,
                    "top_reject_reasons": l.top_reject_reasons or [],
                    "top_filter_reasons": l.top_filter_reasons or [],
                },
                "offline": None
                if o is None
                else {
                    "trades": o.trades,
                    "wr": round(o.win_rate * 100.0, 2),
                    "pf": round(o.pf, 2),
                },
                "diff": None
                if o is None
                else {
                    "wr_pp_offline_minus_exchange": round(o.win_rate * 100.0 - l.ex_win_rate() * 100.0, 2),
                    "trades_offline_minus_exchange": int(o.trades - l.ex_trades),
                },
            }
        )

    total_ex_trades = sum(int(r["live"]["exchange_trades"]) for r in rows)
    total_ex_wins = sum(int((live.get(r["symbol"]) or LiveAgg(symbol=r["symbol"])).ex_wins) for r in rows)
    live_ex_wr = (total_ex_wins / total_ex_trades * 100.0) if total_ex_trades > 0 else 0.0

    total_off_trades = sum(int(r["offline"]["trades"]) for r in rows if r.get("offline"))
    total_off_wins_est = sum(
        float(r["offline"]["trades"]) * (float(r["offline"]["wr"]) / 100.0) for r in rows if r.get("offline")
    )
    off_wr = (total_off_wins_est / total_off_trades * 100.0) if total_off_trades > 0 else 0.0

    return {
        "generated_at_local": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "state_path": str(_state_path().as_posix()),
        "warmup_days": int(warmup_days),
        "window": {
            "start_local": datetime.fromtimestamp(window_start).strftime("%Y-%m-%d %H:%M:%S"),
            "end_local": datetime.fromtimestamp(window_end).strftime("%Y-%m-%d %H:%M:%S"),
            "hours": round((window_end - window_start) / 3600.0, 4),
        },
        "summary": {
            "symbols": len(symbols),
            "live_exchange_trades": int(total_ex_trades),
            "live_exchange_wr_pct": round(live_ex_wr, 2),
            "offline_trades": int(total_off_trades),
            "offline_wr_pct": round(off_wr, 2),
            "wr_gap_pp_offline_minus_exchange": round(off_wr - live_ex_wr, 2),
        },
        "rows": rows,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Rolling 3-hour live vs offline gap analysis (windowed)")
    ap.add_argument("--start", type=str, required=True, help="Local start time, e.g. 2026-04-24 18:21:14")
    ap.add_argument("--step-hours", type=float, default=3.0)
    ap.add_argument("--symbols", type=str, default="AVAXUSDT", help="Comma-separated symbols")
    ap.add_argument("--warmup-days", type=int, default=2)
    ap.add_argument("--include-partial", action="store_true")
    ap.add_argument("--out-dir", type=str, default="docs/baselines/rolling_gap")
    args = ap.parse_args()

    start_ts = _parse_local_dt(args.start)
    if start_ts <= 0:
        raise SystemExit("Invalid --start. Use 'YYYY-MM-DD HH:MM:SS' or unix seconds.")

    step_s = float(args.step_hours) * 3600.0
    if step_s <= 60:
        raise SystemExit("Invalid --step-hours (too small).")

    symbols = [s.strip().upper() for s in str(args.symbols).split(",") if s.strip()]
    if not symbols:
        raise SystemExit("No symbols selected.")

    state_path = _state_path()
    state = _load_state(state_path)
    now = time.time()
    if now <= start_ts:
        raise SystemExit("Now is earlier than start time.")

    out_dir = ROOT / str(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    windows: list[tuple[float, float]] = []
    n = int((now - start_ts) // step_s)
    for i in range(0, n + 1):
        ws = start_ts + i * step_s
        we = ws + step_s
        if we <= now:
            windows.append((ws, we))
        else:
            if bool(args.include_partial) and ws < now:
                windows.append((ws, now))

    if not windows:
        raise SystemExit("No windows to analyze yet. Try --include-partial or wait for the first full 3h window.")

    written: list[str] = []
    for ws, we in windows:
        stamp = datetime.fromtimestamp(we).strftime("%Y%m%d_%H%M%S")
        out_path = out_dir / f"gap_{symbols[0]}_{stamp}.json"
        report = _build_report(
            state=state,
            symbols=symbols,
            window_start=ws,
            window_end=we,
            warmup_days=int(args.warmup_days),
        )
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written.append(str(out_path.as_posix()))

    print(json.dumps({"written": written[-5:], "count": len(written)}, ensure_ascii=False, indent=2), flush=True)
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()

