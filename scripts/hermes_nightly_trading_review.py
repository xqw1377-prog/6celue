"""Hermes nightly trading review — last N hours of live closes.

Writes:
  outputs/hermes_nightly_trading_review/latest.json
  state_live/hermes_audit/hermes_nightly_trading_review.jsonl
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.strategy_chain_automation import (  # noqa: E402
    collect_trades_in_window,
    get_state_dir,
    hermes_analyze,
    utc_iso,
    write_latest,
)


def _env_truthy(name: str, default: str = "1") -> bool:
    return str(os.environ.get(name, default) or default).strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def _summarize(trades: list[dict[str, Any]]) -> dict[str, Any]:
    real = [t for t in trades if not bool(t.get("invalid_for_parity"))]
    unknown = [t for t in trades if bool(t.get("invalid_for_parity"))]
    pnl = sum(float(t.get("pnl_usd") or 0.0) for t in real)
    fees = sum(float(t.get("fee_usd") or 0.0) for t in real)
    wins = sum(1 for t in real if float(t.get("pnl_usd") or 0.0) > 0)
    losses = sum(1 for t in real if float(t.get("pnl_usd") or 0.0) < 0)
    by_sym: dict[str, dict[str, Any]] = {}
    for t in real:
        sym = str(t.get("symbol") or "").upper()
        b = by_sym.setdefault(sym, {"symbol": sym, "n": 0, "pnl_usd": 0.0, "wins": 0})
        b["n"] += 1
        p = float(t.get("pnl_usd") or 0.0)
        b["pnl_usd"] += p
        if p > 0:
            b["wins"] += 1
    return {
        "trades_total": len(real),
        "invalid_or_sync": len(unknown),
        "unknown": len(unknown),
        "wins": wins,
        "losses": losses,
        "win_rate": (wins / len(real)) if real else 0.0,
        "pnl_usd_total": round(pnl, 4),
        "fee_usd_total": round(fees, 4),
        "by_symbol": sorted(by_sym.values(), key=lambda x: x["pnl_usd"]),
    }


def _maybe_redis(payload: dict[str, Any]) -> None:
    url = str(os.environ.get("REDIS_URL") or os.environ.get("V5_REDIS_URL") or "").strip()
    if not url:
        return
    try:
        import redis  # type: ignore

        r = redis.Redis.from_url(url)
        latest_key = str(os.environ.get("ARCHON_REVIEW_LATEST_KEY") or "archon:review:nightly:latest")
        hist_key = str(os.environ.get("ARCHON_REVIEW_HISTORY_KEY") or "archon:review:nightly:history")
        keep = int(os.environ.get("ARCHON_REVIEW_HISTORY_KEEP") or 500)
        raw = json.dumps(payload, ensure_ascii=False)
        r.set(latest_key, raw)
        r.lpush(hist_key, raw)
        r.ltrim(hist_key, 0, max(0, keep - 1))
    except Exception:
        return


def main() -> int:
    ap = argparse.ArgumentParser(description="Hermes nightly trading review")
    ap.add_argument("--hours", type=float, default=24.0)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--use-llm", action="store_true")
    g.add_argument("--no-llm", action="store_true")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    use_llm = bool(args.use_llm) or (not args.no_llm and _env_truthy("V5_HERMES_NIGHTLY_USE_LLM", "1"))
    if args.no_llm:
        use_llm = False

    hours = max(1.0, float(args.hours or 24.0))
    end_ts = time.time()
    start_ts = end_ts - hours * 3600.0
    sd = get_state_dir()
    trades = collect_trades_in_window(sd, start_ts, end_ts)
    stats = _summarize(trades)

    start_utc = datetime.fromtimestamp(start_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    end_utc = datetime.fromtimestamp(end_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    review: dict[str, Any] = {
        "headline": (
            f"{hours:.0f}h 有效平仓 {stats['trades_total']} 笔，"
            f"净 PnL {stats['pnl_usd_total']:+.2f}U，"
            f"胜率 {stats['win_rate']:.0%}，"
            f"同步/无效 {stats['unknown']} 笔"
        ),
        "worst_symbols": [x["symbol"] for x in stats["by_symbol"][:5] if float(x.get("pnl_usd") or 0) < 0],
        "notes": [
            "统计来自 trades.jsonl，已排除 invalid_for_parity。",
            "不要用 exit_audit.jsonl 当实盘真值。",
        ],
    }
    llm = hermes_analyze(
        system="你是交易复盘助手。只根据给定事实给简短结论，不要编造成交。",
        user=json.dumps({"window": {"start_utc": start_utc, "end_utc": end_utc}, "stats": stats}, ensure_ascii=False),
        use_llm=use_llm,
    )
    if llm.get("ok") and llm.get("text"):
        review["llm_summary"] = str(llm.get("text") or "")[:2000]

    payload = {
        "ok": True,
        "generated_at_utc": utc_iso(),
        "window": {"start_utc": start_utc, "end_utc": end_utc, "hours": hours},
        "trade_stats": stats,
        "review": review,
        "llm": {"ok": bool(llm.get("ok")), "content": str(llm.get("text") or ""), "reason": str(llm.get("reason") or "")},
    }

    out_dir = Path(args.out).expanduser() if str(args.out or "").strip() else (ROOT / "outputs" / "hermes_nightly_trading_review")
    if str(args.out or "").strip() and out_dir.suffix.lower() == ".json":
        out_path = out_dir
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        latest = out_path
    else:
        latest = write_latest(out_dir, payload)

    audit = sd / "hermes_audit" / "hermes_nightly_trading_review.jsonl"
    audit.parent.mkdir(parents=True, exist_ok=True)
    audit.open("a", encoding="utf-8").write(
        json.dumps(
            {
                "generated_at_utc": payload["generated_at_utc"],
                "trades_total": stats["trades_total"],
                "pnl_usd_total": stats["pnl_usd_total"],
                "out": str(latest),
            },
            ensure_ascii=False,
        )
        + "\n"
    )
    _maybe_redis(payload)
    print(f"[OK] nightly review -> {latest} trades={stats['trades_total']} pnl={stats['pnl_usd_total']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
