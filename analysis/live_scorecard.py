"""Read-only live scorecard: win rate / net R / net USD before vs after the 2026-10-20 changes.

Changes: TREND/FAST_PROBE new opens paused (14:46), MR may fill RS-empty slots at half risk (evening).
Net = pnl - fees; R = net / risk at entry. RS fills are found from relative_btc_open_selection.jsonl.

    python analysis/live_scorecard.py
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "state_live"
TZ = timezone(timedelta(hours=8))
T0 = datetime(2026, 8, 25, tzinfo=TZ).timestamp()
CHANGE = datetime(2026, 10, 20, 14, 46, tzinfo=TZ).timestamp()


def main() -> None:
    intents = {
        it["client_order_id"]: it
        for it in json.loads((STATE / "order_intents.json").read_text(encoding="utf-8"))["intents"]
        if it.get("client_order_id")
    }
    fills = []
    p = STATE / "relative_btc_open_selection.jsonl"
    if p.exists():
        for b in p.read_bytes().splitlines():
            try:
                r = json.loads(b)
            except Exception:
                continue
            fills += [(c["symbol"], float(r["ts"])) for c in r.get("candidates") or [] if c.get("fill")]
    seen, g = set(), defaultdict(list)
    for b in (STATE / "trades.jsonl").read_bytes().splitlines():
        try:
            r = json.loads(b.decode("utf-8"))
        except Exception:
            continue
        k = r.get("position_lifecycle_id") or r.get("signal_id")
        opened = float(r.get("opened_at") or 0)
        if k in seen or not r.get("closed_at") or opened < T0:
            continue
        seen.add(k)
        it = intents.get(r.get("open_client_order_id") or "") or {}
        ev = it.get("evt_snapshot") or {}
        eng = it.get("origin_engine") or "UNJOINED"
        net = float(r.get("pnl_usd") or 0) - abs(float(r.get("fee_usd") or 0))
        e, sl = float(ev.get("entry_price") or r.get("entry_price") or 0), float(ev.get("stop_loss") or 0)
        risk = float(ev.get("risk_usd") or 0) or (abs(e - sl) * float(r.get("quantity") or 0) if e > 0 and sl > 0 else 0.0)
        period = "after" if opened >= CHANGE else "before"
        rs_fill = any(s == r.get("symbol") and 0 <= opened - ts <= 120 for s, ts in fills)
        row = (net, net / risk if risk > 0 else np.nan, opened)
        g[(period, "ALL")].append(row)
        g[(period, eng)].append(row)
        if eng == "MR" and period == "after":
            g[(period, "MR rs_fill" if rs_fill else "MR ranked")].append(row)

    def line(tag, v):
        net = np.array([x[0] for x in v])
        R = np.array([x[1] for x in v if x[1] == x[1]])
        days = max((max(x[2] for x in v) - min(x[2] for x in v)) / 86400, 1.0)
        print(f"  {tag:14s} n={len(v):4d} win={(net > 0).mean() * 100:4.0f}% expR={R.mean() if len(R) else float('nan'):+.3f} "
              f"net={net.sum():+8.2f}U per_trade={net.mean():+.3f}U per_day={net.sum() / days:+6.2f}U")

    for period in ("before", "after"):
        start = datetime.fromtimestamp(T0 if period == "before" else CHANGE, TZ)
        print(f"== {period} (opened from {start:%m-%d %H:%M}) ==")
        for key in sorted(k for k in g if k[0] == period):
            line(key[1], g[key])
    n_after = len(g.get(("after", "ALL"), []))
    print(f"\nafter-change closed trades: {n_after}. Under ~100 trades, win rate and expR are noise "
          f"(1 se of expR ~ 0.04R at n=100); compare per_day and expR again at 100+ and 300+.")


if __name__ == "__main__":
    main()
