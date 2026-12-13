"""Where live MR loses vs the pure ladder: actual net R minus 1m-replay baseline, grouped by live exit reason."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from replay_wf import BASE, SPLIT, STATE, fetch_1m, golden, load_entries, params, simulate  # noqa: E402

reasons = {}
for b in (STATE / "trades.jsonl").read_bytes().splitlines():
    try:
        r = json.loads(b.decode("utf-8"))
    except Exception:
        continue
    if r.get("opened_at"):
        reasons[(r.get("symbol"), round(float(r["opened_at"]), 3))] = (r.get("exit_reason_cn") or "-", str(r.get("close_client_order_id") or "")[:4])

entries = load_entries()
g = defaultdict(list)
for t in entries:
    k = fetch_1m(t["symbol"], t["open"] - 120, t["open"] + 60)
    rep = simulate(t, k, params(t["symbol"], BASE)) - t["fee_r"]
    act = t["actual_R"] - t["fee_r"]
    why, pref = reasons.get((t["symbol"], round(t["open"], 3)), ("?", ""))
    g[f"{why} [{pref or '-'}]"].append((act, rep, t["open"] >= SPLIT))

print(f"{'live exit reason [close coid]':34s} {'n':>4s} {'actual':>8s} {'replay':>8s} {'gap/trade':>10s} {'gap sum':>8s}")
tot = 0.0
for k, v in sorted(g.items(), key=lambda kv: sum(a - r for a, r, _ in kv[1])):
    a = np.array([x[0] for x in v])
    r = np.array([x[1] for x in v])
    tot += (a - r).sum()
    print(f"{k:34s} {len(v):4d} {a.mean():+8.3f} {r.mean():+8.3f} {(a - r).mean():+10.3f} {(a - r).sum():+8.1f}")
print(f"total gap {tot:+.1f}R over {len(entries)} trades")
