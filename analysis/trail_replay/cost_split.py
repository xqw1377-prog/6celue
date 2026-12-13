"""Split MR backtest expectancy (L_live_elif) into gross / fee / funding, per coin and side."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
rows = []
for f in sorted((HERE / "bt2y").glob("*.json")):
    res = json.loads(f.read_text(encoding="utf-8"))
    cps = res["params"]["cost"]
    for t in res["variants"]["L_live_elif"]:
        rows.append((res["coin"], t["side"], t["r"], t["cost_r"], t["fund_r"], t["sd_pct"], t["why"], cps, t["ts"]))
    d0 = datetime.fromtimestamp(res["ts0"] / 1000, timezone.utc).date()
    d1 = datetime.fromtimestamp(res["ts1"] / 1000, timezone.utc).date()
    print(f"{res['coin']:7s} data {d0}..{d1} cost/side={cps:.5f} trail={res['params']['trail_step']} "
          f"atr_sl={res['params']['atr_sl']} max_rr={res['params']['max_rr']}")

coin = np.array([r[0] for r in rows])
side = np.array([r[1] for r in rows])
net = np.array([r[2] for r in rows])
fee = np.array([r[3] for r in rows])
fund = np.array([r[4] for r in rows])
sdp = np.array([r[5] for r in rows])
why = np.array([r[6] for r in rows])
gross = net + fee - fund


def line(tag, m):
    if not m.any():
        return
    print(f"{tag:10s} n={m.sum():6d} gross={gross[m].mean():+.3f} fee={-fee[m].mean():+.3f} fund={fund[m].mean():+.3f} "
          f"net={net[m].mean():+.3f} | stop={np.median(sdp[m]) * 100:.2f}% fee/stop={np.median(fee[m]):.3f}R "
          f"win_gross={(gross[m] > 0).mean() * 100:.0f}% win_net={(net[m] > 0).mean() * 100:.0f}%")


print("\n== all ==")
line("ALL", np.ones(len(net), bool))
line("LONG", side == 0)
line("SHORT", side == 1)
print("\n== by stop width (stop distance % of price) ==")
for lo, hi in [(0, 0.004), (0.004, 0.006), (0.006, 0.008), (0.008, 0.012), (0.012, 1)]:
    line(f"{lo * 100:.1f}-{hi * 100:.1f}%", (sdp >= lo) & (sdp < hi))
print("\n== by exit reason ==")
for w in sorted(set(why)):
    line(w, why == w)
print("\n== by coin ==")
for c in sorted(set(coin)):
    line(c, coin == c)
print("\n== fee sensitivity: net expR if cost/side were x ==")
for k in [0.0, 0.5, 1.0]:
    print(f"  fee x{k:.1f}: net={(gross - k * fee + fund).mean():+.3f}  sumR={(gross - k * fee + fund).sum():+.0f}")
