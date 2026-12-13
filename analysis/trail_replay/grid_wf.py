"""Walk-forward grid over MR exit params (live elif ladder), one global multiplier set for all coins.

Each combo scales every coin's golden atr_sl / trailing_step / max_rr. Selection uses trades entered before
SPLIT only; the chosen combo is then judged on trades entered after SPLIT.

    python grid_wf.py   -> report_grid_wf.json
"""
from __future__ import annotations

import itertools
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from bt_mr_trail_2y import COINS, Variant, run_variant  # noqa: E402

SPLIT = int(datetime(2026, 2, 1, tzinfo=timezone.utc).timestamp() * 1000)
T0 = int(datetime(2025, 6, 15, tzinfo=timezone.utc).timestamp() * 1000)
STOP = [0.5, 0.7, 1.0]
TRAIL = [1.0, 1.5, 2.0, 3.0]
RR = [0.5, 1.0, 1.5]
COMBOS = list(itertools.product(STOP, TRAIL, RR))
LIVE = Variant("L_live_elif", live_elif=True)


def run_coin(coin: str) -> dict:
    z = np.load(HERE / "bt2y" / f"{coin}_arrays.npz")
    p0 = json.loads(str(z["p"]))
    ts = z["ts"]
    out = {}
    for s, t, r in COMBOS:
        p = dict(p0, atr_sl=p0["atr_sl"] * s, trail_step=p0["trail_step"] * t, max_rr=p0["max_rr"] * r)
        tr = run_variant(LIVE, z["H"], z["L"], z["C"], z["O"], z["atr"], z["atr_mean"], z["sig_r"], z["sig_s"], p)
        out[f"{s}|{t}|{r}"] = [(int(ts[x["eb"]]), x["r"]) for x in tr if ts[x["eb"]] >= T0]
    return {"coin": coin, "res": out}


def agg(rows, lo, hi):
    x = np.array([r for t, r in rows if lo <= t < hi])
    return x


def main() -> None:
    with ProcessPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(run_coin, COINS))
    base = "1.0|1.0|1.0"
    keys = [f"{s}|{t}|{r}" for s, t, r in COMBOS]
    big = 1 << 62

    def half(k, lo, hi, coin=None):
        rows = []
        for res in results:
            if coin is None or res["coin"] == coin:
                rows.extend(res["res"][k])
        return agg(rows, lo, hi)

    def quarters(k):
        q = {}
        for res in results:
            for t, r in res["res"][k]:
                if t >= SPLIT:
                    d = datetime.fromtimestamp(t / 1000, timezone.utc)
                    q.setdefault(f"{d.year}Q{(d.month - 1) // 3 + 1}", []).append(r)
        return {a: float(np.sum(b)) for a, b in q.items()}

    table = []
    for k in keys:
        a, b = half(k, 0, SPLIT), half(k, SPLIT, big)
        table.append((k, len(a), a.mean(), a.sum(), (a > 0).mean(), len(b), b.mean(), b.sum(), (b > 0).mean()))
    table.sort(key=lambda r: -r[2])
    print(f"{'stop|trail|rr':16s} {'n1':>6s} {'exp1':>7s} {'sum1':>8s} {'win1':>5s} | {'n2':>6s} {'exp2':>7s} {'sum2':>8s} {'win2':>5s}")
    for r in table:
        mark = "  <- live" if r[0] == base else ""
        print(f"{r[0]:16s} {r[1]:6d} {r[2]:+7.4f} {r[3]:+8.1f} {r[4] * 100:4.0f}% | {r[5]:6d} {r[6]:+7.4f} {r[7]:+8.1f} {r[8] * 100:4.0f}%{mark}")

    best = table[0][0]
    print(f"\nchosen on first half: {best}")
    qb, qs = quarters(base), quarters(best)
    qwin = sum(1 for q in qb if qs.get(q, 0) > qb[q])
    print("second-half quarters sumR live vs chosen:", {q: (round(qb[q], 1), round(qs.get(q, 0), 1)) for q in sorted(qb)},
          f"better {qwin}/{len(qb)}")
    cwin = 0
    for c in COINS:
        b0, b1 = half(base, SPLIT, big, c), half(best, SPLIT, big, c)
        better = b1.sum() > b0.sum()
        cwin += better
        print(f"  {c:7s} live n={len(b0):4d} exp={b0.mean():+.3f} sum={b0.sum():+6.1f} | chosen n={len(b1):4d} "
              f"exp={b1.mean():+.3f} sum={b1.sum():+6.1f} {'better' if better else ''}")
    print(f"coins better in second half: {cwin}/{len(COINS)}")
    (HERE / "report_grid_wf.json").write_text(json.dumps({"split": SPLIT, "table": table, "chosen": best}, indent=1),
                                              encoding="utf-8")


if __name__ == "__main__":
    main()
