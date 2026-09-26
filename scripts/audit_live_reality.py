"""Live reality check: true realised PnL / fees / WR from execution_events.jsonl.

Read-only. Separates REAL exchange fills from shadow/replay accounting.
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict
from pathlib import Path

SD = Path(__file__).resolve().parent.parent / "state_live"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    args = ap.parse_args()
    since = time.time() - args.days * 86400

    p = SD / "execution_events.jsonl"
    rows = []
    with p.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            ts = float(d.get("ts") or 0)
            if ts > 1e11:
                ts /= 1000.0
            if ts >= since:
                d["_ts"] = ts
                rows.append(d)

    print("=" * 74)
    print(f"EXECUTION EVENTS  last {args.days}d   n={len(rows)}")
    print("=" * 74)
    print("event types:")
    for k, v in Counter(str(r.get("event") or "?") for r in rows).most_common(25):
        print(f"   {k:<32} {v}")
    print("\nstages:")
    for k, v in Counter(str(r.get("stage") or "?") for r in rows).most_common(15):
        print(f"   {k:<32} {v}")

    # Find events carrying realised pnl / fee in payload
    print()
    print("=" * 74)
    print("PAYLOAD KEYS BY EVENT (looking for realised pnl / fee)")
    print("=" * 74)
    seen: dict[str, set] = defaultdict(set)
    sample: dict[str, dict] = {}
    for r in rows:
        pl = r.get("payload")
        if isinstance(pl, str):
            try:
                pl = json.loads(pl)
            except Exception:
                pl = None
        if isinstance(pl, dict):
            ev = str(r.get("event") or "?")
            seen[ev].update(pl.keys())
            if ev not in sample:
                sample[ev] = pl
    for ev, keys in sorted(seen.items()):
        hit = [k for k in keys if any(x in k.lower() for x in ("pnl", "fee", "commission", "realized", "profit"))]
        star = "  <<< PNL/FEE" if hit else ""
        print(f"\n{ev}{star}")
        print("   keys:", ", ".join(sorted(keys))[:400])
        if hit:
            print("   pnl/fee keys:", hit)
            print("   sample:", json.dumps({k: sample[ev].get(k) for k in hit}, ensure_ascii=False)[:300])

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
