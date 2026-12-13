"""Walk-forward coin selection for MR (L_live_elif): pick coins on the first half, test on the second half."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
SPLIT = int(datetime(2026, 2, 1, tzinfo=timezone.utc).timestamp() * 1000)
DROP_FULL = {"WLD", "RENDER", "ENA", "HYPE", "BCH", "TIA"}

trades = []
for f in sorted((HERE / "bt2y").glob("*.json")):
    res = json.loads(f.read_text(encoding="utf-8"))
    for t in res["variants"]["L_live_elif"]:
        if t["ts"] >= int(datetime(2025, 6, 15, tzinfo=timezone.utc).timestamp() * 1000):
            trades.append((t["ts"], res["coin"], t["r"], t["r"] + t["cost_r"] - t["fund_r"]))
trades.sort()
ts = np.array([t[0] for t in trades])
coin = np.array([t[1] for t in trades])
net = np.array([t[2] for t in trades])
gross = np.array([t[3] for t in trades])
coins = sorted(set(coin))


def stats(tag, m):
    x = net[m]
    if not len(x):
        print(f"{tag:34s} n=0")
        return
    eq = np.cumsum(x)
    mdd = float(np.max(np.maximum.accumulate(np.concatenate([[0.0], eq]))[1:] - eq))
    months = (ts[m][-1] - ts[m][0]) / 86400000 / 30.4
    print(f"{tag:34s} n={len(x):6d} net={x.mean():+.4f} gross={gross[m].mean():+.4f} sumR={x.sum():+8.1f} "
          f"maxDD={mdd:6.1f}R  R/month={x.sum() / max(months, 1e-9):+6.1f}")


first, second = ts < SPLIT, ts >= SPLIT
print(f"split {datetime.fromtimestamp(SPLIT / 1000, timezone.utc).date()}  "
      f"first n={first.sum()} second n={second.sum()}\n")

for crit in ["gross", "net"]:
    src = gross if crit == "gross" else net
    keep = {c for c in coins if src[first & (coin == c)].mean() > 0} if first.any() else set()
    sel = np.isin(coin, list(keep))
    print(f"== select on first-half {crit}>0: keep {len(keep)}: {','.join(sorted(keep))}")
    stats("  second half, all coins", second)
    stats("  second half, selected", second & sel)
    stats("  second half, dropped", second & ~sel)
    print()

print("== stability: per-coin first vs second half net expR ==")
agree = 0
for c in coins:
    a, b = net[first & (coin == c)], net[second & (coin == c)]
    s = (a.mean() > 0) == (b.mean() > 0) if len(a) and len(b) else False
    agree += s
    print(f"  {c:7s} first={a.mean() if len(a) else float('nan'):+.3f}(n={len(a):4d}) "
          f"second={b.mean() if len(b) else float('nan'):+.3f}(n={len(b):4d}) {'same-sign' if s else ''}")
print(f"  sign agreement {agree}/{len(coins)}  "
      f"corr={np.corrcoef([net[first & (coin == c)].mean() for c in coins], [net[second & (coin == c)].mean() for c in coins])[0, 1]:+.2f}")

print("\n== full period (in-sample, for reference): drop gross<0 coins ==")
stats("  all coins", np.ones(len(net), bool))
stats("  drop " + ",".join(sorted(DROP_FULL)), ~np.isin(coin, list(DROP_FULL)))
