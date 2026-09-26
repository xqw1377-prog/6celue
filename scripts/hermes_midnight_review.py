"""Hermes 0:00 review — daily coin drift + optional meeting-style LLM.

Writes:
  outputs/hermes_midnight_review/latest.json
  state_live/hermes_audit/hermes_midnight_review.jsonl
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.strategy_chain_automation import (  # noqa: E402
    agent_snapshot_for_symbol,
    collect_trades_in_window,
    coin_to_symbol,
    enrich_latest_with_fingerprint,
    get_state_dir,
    hermes_analyze,
    read_json,
    resolve_scope_coins,
    summarize_trades_by_symbol,
    utc_iso,
    write_latest,
)


def _load_gate_blocks(state_dir: Path, start_ts: float) -> dict[str, Counter[str]]:
    path = state_dir / "execution_events.jsonl"
    by: dict[str, Counter[str]] = {}
    if not path.exists():
        return by
    try:
        with path.open("rb") as fb:
            fb.seek(0, 2)
            size = fb.tell()
            fb.seek(max(0, size - 6_000_000), 0)
            raw = fb.read()
        txt = raw.decode("utf-8", errors="replace")
        for line in txt.splitlines()[1:]:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            if str(d.get("event") or "") != "GATE_BLOCKED":
                continue
            ts = float(d.get("ts") or 0.0)
            if ts > 1e11:
                ts /= 1000.0
            if ts < start_ts:
                continue
            sym = str(d.get("symbol") or "").upper()
            reason = str(d.get("reason") or "GATE_BLOCKED").split("(")[0][:80]
            if not sym:
                continue
            by.setdefault(sym, Counter())[reason] += 1
    except Exception:
        return by
    return by


def _metrics_from_bucket(b: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(b, dict) or int(b.get("trade_count") or 0) <= 0:
        return {"wr_pct": 0.0, "pf": 0.0, "max_cl": 0, "dd_pct": 0.0, "n": 0, "pnl_usd": 0.0}
    n = int(b.get("trade_count") or 0)
    wins = int(b.get("win_count") or 0)
    pnl = float(b.get("total_pnl_usd") or 0.0)
    return {
        "wr_pct": round(100.0 * wins / n, 2) if n else 0.0,
        "pf": 0.0,
        "max_cl": 0,
        "dd_pct": 0.0,
        "n": n,
        "pnl_usd": round(pnl, 4),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Hermes midnight review")
    ap.add_argument("--days", type=int, default=1)
    ap.add_argument("--auto-sync", action="store_true")
    ap.add_argument("--use-llm", action="store_true")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--fast", action="store_true")
    ap.add_argument("--pool12-meta", default="")
    ap.add_argument("--parity-report", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    use_llm = bool(args.use_llm) and not bool(args.no_llm) and not bool(args.fast)
    if args.use_llm and not args.no_llm and not args.fast:
        use_llm = True
    if args.no_llm or args.fast:
        use_llm = False

    days = max(1, int(args.days or 1))
    end_ts = time.time()
    start_ts = end_ts - days * 86400.0
    sd = get_state_dir()
    coins, scope_src = resolve_scope_coins("chain", state_dir=sd)
    trades = collect_trades_in_window(sd, start_ts, end_ts)
    by_sym = summarize_trades_by_symbol(trades)
    gates = _load_gate_blocks(sd, start_ts)

    parity_path = Path(str(args.parity_report or "").strip() or (ROOT / "outputs" / "strategy_chain_replay_24h" / "latest.json"))
    parity = read_json(parity_path) if parity_path.exists() else {}
    sel = parity.get("parity_report_selection") if isinstance(parity.get("parity_report_selection"), dict) else {}
    if not sel and isinstance(parity.get("summary"), dict):
        sel = parity.get("summary") or {}
    parity_available = bool(parity_path.exists() and (sel or parity))

    drift_rows: list[dict[str, Any]] = []
    reviews: list[dict[str, Any]] = []
    for coin in coins:
        if str(coin).upper() == "BTC":
            continue
        sym = coin_to_symbol(coin)
        bucket = by_sym.get(sym) or {}
        metrics = _metrics_from_bucket(bucket)
        snap = agent_snapshot_for_symbol(sd, sym)
        top_filters = [f"{k}:{v}" for k, v in (gates.get(sym) or Counter()).most_common(3)]
        flags: list[str] = []
        if metrics["n"] >= 3 and metrics["wr_pct"] < 45:
            flags.append("low_win_rate")
        if metrics["n"] >= 2 and metrics["pnl_usd"] < 0:
            flags.append("day_loss")
        if any("OmegaTooLow" in x for x in top_filters):
            flags.append("omega_pipeline")
        if any("TierBlocked" in x for x in top_filters):
            flags.append("tier_blocked")
        if str(snap.get("last_reject_reason") or "").startswith("OpenQuality"):
            flags.append("open_quality")
        needs = bool(flags)
        row = {
            "symbol": sym,
            "coin": str(coin).upper(),
            "needs_review": needs,
            "drift_flags": flags,
            "top_filter_reasons": top_filters,
            "match_stats": {
                "strict_linked_matched": int(sel.get("strict_linked_matched") or 0),
            },
            "metrics": metrics,
            "agent": snap,
        }
        drift_rows.append(row)
        if needs:
            reviews.append(
                {
                    "symbol": sym,
                    "drift_flags": flags,
                    "active": {"metrics": metrics},
                    "candidate": {"metrics": {}},
                    "candidate_better": False,
                    "candidate_better_reasons": ["no_candidate_this_run"],
                    "llm_analysis": {},
                }
            )

    meeting: dict[str, Any] = {}
    llm = {"ok": False, "content": "", "reason": "skipped"}
    if use_llm:
        llm = hermes_analyze(
            system="你是日内交易复盘助手。根据亏损币、拦截原因给可执行建议，不要编造回测数字。",
            user=json.dumps(
                {
                    "days": days,
                    "scope": scope_src,
                    "needs_review": [r["symbol"] for r in reviews],
                    "drift_rows": drift_rows[:16],
                },
                ensure_ascii=False,
            ),
            use_llm=True,
        )
        meeting = {
            "review": {
                "needs_review": [r["symbol"] for r in reviews],
                "summary": str(llm.get("text") or "")[:3000],
            },
            "llm": {"content": str(llm.get("text") or ""), "ok": bool(llm.get("ok"))},
        }
        if llm.get("ok") and reviews:
            reviews[0]["llm_analysis"] = {"content": str(llm.get("text") or "")[:800]}

    synced: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    if args.auto_sync:
        blocked.append({"reason": "no_candidate_to_sync", "detail": "midnight review does not invent golden candidates"})

    payload = enrich_latest_with_fingerprint(
        {
            "ok": True,
            "generated_at_utc": utc_iso(),
            "review_count": len(reviews),
            "synced": synced,
            "blocked": blocked,
            "reviews": reviews,
            "drift_rows": drift_rows,
            "meeting_review": meeting,
            "inputs": {
                "days": days,
                "scope": scope_src,
                "auto_sync": bool(args.auto_sync),
                "fast": bool(args.fast),
                "parity_report": str(parity_path) if parity_path.exists() else "",
                "parity_report_selection": {
                    "available": bool(parity_available and sel),
                    "coverage": int(sel.get("coverage") or 0),
                    "expected": int(sel.get("expected") or sel.get("symbol_count") or 0),
                    "live_closes": int(sel.get("live_closes") or sel.get("live_trade_count") or 0),
                    "strict_linked_matched": int(sel.get("strict_linked_matched") or 0),
                },
                "pool12_meta": str(args.pool12_meta or ""),
            },
            "llm": llm,
        },
        state_dir=sd,
    )

    out_dir = Path(args.out).expanduser() if str(args.out or "").strip() else (ROOT / "outputs" / "hermes_midnight_review")
    if str(args.out or "").strip() and out_dir.suffix.lower() == ".json":
        latest = out_dir
        latest.parent.mkdir(parents=True, exist_ok=True)
        latest.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    else:
        latest = write_latest(out_dir, payload)

    audit = sd / "hermes_audit" / "hermes_midnight_review.jsonl"
    audit.parent.mkdir(parents=True, exist_ok=True)
    audit.open("a", encoding="utf-8").write(
        json.dumps(
            {
                "generated_at_utc": payload["generated_at_utc"],
                "review_count": len(reviews),
                "out": str(latest),
            },
            ensure_ascii=False,
        )
        + "\n"
    )
    print(f"[OK] midnight review -> {latest} reviews={len(reviews)} drift={sum(1 for r in drift_rows if r['needs_review'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
