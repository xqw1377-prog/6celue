"""Counterfactual: do MR candidates deferred by relative-BTC selection do worse than selected ones?

Candidates come from state_live/relative_btc_open_selection.jsonl (every candidate that reached the selector,
after all signal/permission gates). Each (symbol, side) is de-duplicated to its first appearance per 30 min.
Entry = 1m close of the candidate minute; stop distance = that coin's median live MR stop %; exits follow the
live elif ladder with golden params; fee = live median fee R. Same treatment for both groups.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from replay_wf import BASE, load_entries, params, simulate  # noqa: E402

ROOT = HERE.parents[1]
TZ = timezone(timedelta(hours=8))
DEDUP_S = 1800

live = load_entries()
stop_pct = defaultdict(list)
for t in live:
    stop_pct[t["symbol"]].append(abs(t["entry"] - t["stop"]) / t["entry"])
med_stop = {s: float(np.median(v)) for s, v in stop_pct.items()}
fee_r = float(np.median([t["fee_r"] for t in live]))

cands, last = [], {}
for b in (ROOT / "state_live" / "relative_btc_open_selection.jsonl").read_bytes().splitlines():
    try:
        r = json.loads(b)
    except Exception:
        continue
    for c in r.get("candidates") or []:
        k = (c["symbol"], c["side"])
        if r["ts"] - last.get(k, -1e18) < DEDUP_S:
            continue
        last[k] = r["ts"]
        det = str(c.get("detail") or "")
        grp = "selected" if c.get("selected") else ("deferred_not_pref" if "NOT_PREFERRED" in det else "deferred_other")
        cands.append({"symbol": c["symbol"], "side": 1 if c["side"] == "LONG" else -1, "ts": float(r["ts"]), "grp": grp})

kl = {}
res = defaultdict(list)
for c in cands:
    s = c["symbol"]
    if s not in med_stop:
        continue
    if s not in kl:
        f = HERE / "klines_1m" / f"{s}.npy"
        if not f.exists():
            continue
        kl[s] = np.load(f)
    k = kl[s]
    p = params(s, BASE)
    if c["ts"] + p["max_hold_min"] * 60 > k[-1, 0] / 1000 or c["ts"] < k[0, 0] / 1000:
        continue
    i = int(np.searchsorted(k[:, 0], c["ts"] * 1000, side="right")) - 1
    e = float(k[i, 3])
    sd = e * med_stop[s]
    t = {"symbol": s, "side": c["side"], "entry": e, "stop": e - c["side"] * sd, "open": float(k[i, 0]) / 1000 + 60}
    r = simulate(t, k, p) - fee_r
    res[c["grp"]].append((r, c["side"], datetime.fromtimestamp(c["ts"], TZ).strftime("%m-%d")))

print(f"fee_r={fee_r:.3f}  coins={len(med_stop)}")
for g, v in sorted(res.items()):
    x = np.array([a for a, _, _ in v])
    se = x.std() / max(len(x), 1) ** 0.5
    print(f"{g:18s} n={len(x):5d} expR={x.mean():+.3f} (se {se:.3f}) win={(x > 0).mean() * 100:3.0f}%  sumR={x.sum():+7.1f}")
    for sd_, nm in ((1, "LONG"), (-1, "SHORT")):
        y = np.array([a for a, s_, _ in v if s_ == sd_])
        if len(y):
            print(f"   {nm:5s} n={len(y):5d} expR={y.mean():+.3f}")
print("\n== by half (split 10-14) ==")
for g, v in sorted(res.items()):
    a = np.array([r for r, _, d in v if d < "10-14"])
    b = np.array([r for r, _, d in v if d >= "10-14"])
    print(f"{g:18s} before n={len(a):4d} expR={a.mean() if len(a) else 0:+.3f} | after n={len(b):4d} expR={b.mean() if len(b) else 0:+.3f}")
