"""Static daily-loss counterfactual on historical fills only.

Touching the line only blocks subsequent NEW risk that day.
Does not claim portfolio would recover the skipped PnL amount.
No production changes.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
STATE = ROOT / "state_live"
OUT = Path(__file__).resolve().parent / "out"
TZ = timezone(timedelta(hours=8))
CUT_A0 = datetime(2026, 11, 1, tzinfo=TZ).timestamp()
CUT_B1 = datetime(2026, 12, 4, tzinfo=TZ).timestamp()


def main():
    # day-start equity from first snapshot each day
    day_eq0 = {}
    with (STATE / "equity_snapshots.jsonl").open(encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            ts = float(r["ts"])
            if ts < CUT_A0 or ts >= CUT_B1:
                continue
            d = datetime.fromtimestamp(ts, TZ).strftime("%Y-%m-%d")
            if d not in day_eq0:
                day_eq0[d] = float(r["equity"])

    trades = []
    for line in (OUT / "risk_ledger_nov2026.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        trades.append(json.loads(line))
    trades.sort(key=lambda r: r["opened_at"])

    results = {}
    for limit in (3.0, 4.0, 10.0):
        skipped = []
        kept = []
        tripped_days = set()
        # cumulative closed pnl by day as proxy for "daily trade pnl"
        # (breaker uses daily trade pnl + equity — we approximate with closed net after each close)
        # For open-time gating we use running closed-net since day start vs day_eq0.
        day_closed = defaultdict(float)
        for t in trades:
            d = t["day"]
            eq0 = day_eq0.get(d)
            if eq0 and eq0 > 0:
                pct = day_closed[d] / eq0 * 100.0
                if pct <= -limit:
                    tripped_days.add(d)
                    skipped.append(t)
                    # still accumulate if it had closed historically? NO — skipped means never opened
                    continue
            kept.append(t)
            day_closed[d] += float(t["net_usd"])

        skipped_net = sum(t["net_usd"] for t in skipped)
        kept_net = sum(t["net_usd"] for t in kept)
        baseline_net = sum(t["net_usd"] for t in trades)
        results[str(limit)] = {
            "limit_pct": limit,
            "n_kept": len(kept),
            "n_skipped": len(skipped),
            "skipped_net_usd_static": round(skipped_net, 4),
            "kept_net_usd_static": round(kept_net, 4),
            "baseline_net_usd": round(baseline_net, 4),
            "static_delta_vs_baseline": round(kept_net - baseline_net, 4),
            "days_tripped": sorted(tripped_days),
            "skipped_by_day": {
                d: {
                    "n": sum(1 for t in skipped if t["day"] == d),
                    "net": round(sum(t["net_usd"] for t in skipped if t["day"] == d), 4),
                }
                for d in sorted({t["day"] for t in skipped})
            },
            "caveat": (
                "Static fill replay only: skips later opens after cumulative closed net "
                "breaches -limit vs day-start equity. Ignores open risk, funding, and "
                "path dependence. Not a guaranteed saved amount."
            ),
        }

    (OUT / "daily_loss_static_replay.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
