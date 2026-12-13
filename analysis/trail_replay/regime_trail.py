"""Single pre-stated hypothesis: wider trail helps only when the coin regime at entry is STRONG_UP/STRONG_DOWN.

Paired per-trade diff (trail x2 / x1.5 minus live config) by regime class, first vs second half.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from replay_wf import BASE, SPLIT, STATE, load_entries, params, simulate  # noqa: E402

intents = {
    it["client_order_id"]: it
    for it in json.loads((STATE / "order_intents.json").read_text(encoding="utf-8"))["intents"]
    if it.get("client_order_id")
}
reg_by_open = {}
for b in (STATE / "trades.jsonl").read_bytes().splitlines():
    try:
        r = json.loads(b.decode("utf-8"))
    except Exception:
        continue
    it = intents.get(r.get("open_client_order_id") or "")
    if it and r.get("opened_at"):
        reg_by_open[(r["symbol"], round(float(r["opened_at"]), 3))] = str((it.get("evt_snapshot") or {}).get("regime") or "-").upper()

entries = load_entries()
cls = np.array(["TREND" if reg_by_open.get((t["symbol"], round(t["open"], 3)), "").startswith("STRONG") else "OTHER" for t in entries])
first = np.array([t["open"] < SPLIT for t in entries])
kl = {s: np.load(HERE / "klines_1m" / f"{s}.npy") for s in {t["symbol"] for t in entries}}
base = np.array([simulate(t, kl[t["symbol"]], params(t["symbol"], BASE)) for t in entries])
for tm in (1.5, 2.0):
    alt = np.array([simulate(t, kl[t["symbol"]], params(t["symbol"], (tm, (0.5, 1.0), 1.0))) for t in entries])
    d = alt - base
    print(f"trail x{tm}:")
    for c in ("TREND", "OTHER"):
        for h, m in (("1st", first), ("2nd", ~first)):
            s = m & (cls == c)
            x = d[s]
            se = x.std() / max(len(x), 1) ** 0.5
            print(f"  {c:5s} {h} n={s.sum():3d} diff={x.mean():+.3f} (se {se:.3f})")
