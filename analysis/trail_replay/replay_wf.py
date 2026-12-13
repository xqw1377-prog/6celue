"""Walk-forward 1m replay of live MR entries over exit-config grids (live elif ladder, config-only knobs).

Entries: every live MR trade since T0 that joins to its intent (fill price, initial stop, qty, real fee).
Each combo scales golden trailing_step / max_rr and moves stage1/stage2; the ladder itself is the
engine/trader.py exclusive elif chain. Pick on trades opened before SPLIT, judge after SPLIT with a paired
per-trade comparison against the baseline (same entries, so differences are exit-only).

    python replay_wf.py
"""
from __future__ import annotations

import itertools
import json
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from replay_mr_trail import STATE, fetch_1m, golden  # noqa: E402

TZ = timezone(timedelta(hours=8))
T0 = datetime(2026, 8, 25, tzinfo=TZ).timestamp()
SPLIT = datetime(2026, 9, 25, tzinfo=TZ).timestamp()
TRAIL = [1.0, 1.5, 2.0, 3.0]
STAGES = [(0.5, 1.0), (0.75, 1.5), (1.0, 2.0)]
RR = [1.0, 1.5]
COMBOS = list(itertools.product(TRAIL, STAGES, RR))
BASE = (1.0, (0.5, 1.0), 1.0)
BOOT = 5000


def load_entries() -> list[dict]:
    intents = {
        it["client_order_id"]: it
        for it in json.loads((STATE / "order_intents.json").read_text(encoding="utf-8"))["intents"]
        if it.get("client_order_id")
    }
    seen, out = set(), []
    for b in (STATE / "trades.jsonl").read_bytes().splitlines():
        try:
            r = json.loads(b.decode("utf-8"))
        except Exception:
            continue
        k = r.get("position_lifecycle_id") or r.get("signal_id")
        if k in seen or not r.get("closed_at") or float(r.get("opened_at") or 0) < T0:
            continue
        seen.add(k)
        it = intents.get(r.get("open_client_order_id") or "")
        if not it or it.get("origin_engine") != "MR":
            continue
        ev = it.get("evt_snapshot") or {}
        e, x, sl = float(r.get("entry_price") or 0), float(r.get("exit_price") or 0), float(ev.get("stop_loss") or 0)
        q = float(r.get("quantity") or 0)
        side = 1 if it.get("side") == "LONG" else -1
        if e <= 0 or sl <= 0 or q <= 0 or (side == 1 and sl >= e) or (side == -1 and sl <= e):
            continue
        sd = abs(e - sl)
        out.append({
            "symbol": r["symbol"], "side": side, "entry": e, "stop": sl, "open": float(r["opened_at"]),
            "fee_r": abs(float(r.get("fee_usd") or 0)) / (sd * q),
            "actual_R": side * (x - e) / sd if x > 0 else 0.0,
        })
    out.sort(key=lambda t: t["open"])
    return out


def simulate(t: dict, k: np.ndarray, p: dict) -> float:
    ep, sd, side = t["entry"], abs(t["entry"] - t["stop"]), t["side"]
    tsl, best = t["stop"], 0.0
    start_ms = t["open"] * 1000
    i0 = int(np.searchsorted(k[:, 0], start_ms - 60_000, side="right"))
    end_ms = start_ms + p["max_hold_min"] * 60_000
    for i in range(i0, len(k)):
        ts, hi, lo, cl = k[i]
        if ts > end_ms:
            return side * (cl - ep) / sd
        if (side == 1 and lo <= tsl) or (side == -1 and hi >= tsl):
            return side * (tsl - ep) / sd
        best = max(best, (hi - ep) / sd if side == 1 else (ep - lo) / sd)
        if best >= p["max_rr"]:
            return p["max_rr"]
        if best >= p["stage3"]:
            lock = best * (1 - (0.10 if best >= 3.0 else 0.30))
        elif best >= p["stage2"]:
            lock = 0.5
        elif best >= p["stage1"]:
            lock = 0.0
        elif best >= p["trail_step"]:
            lock = best - p["trail_step"]
        else:
            continue
        cand = ep + side * lock * sd
        tsl = max(tsl, cand) if side == 1 else min(tsl, cand)
    return side * ((k[-1, 3] if len(k) else ep) - ep) / sd


def params(sym: str, combo) -> dict:
    tm, (s1, s2), rr = combo
    g = golden(sym)
    p = dict(g, trail_step=g["trail_step"] * tm, max_rr=g["max_rr"] * rr)
    if (s1, s2) != (0.5, 1.0):
        p["stage1"], p["stage2"] = s1, s2
    p["stage3"] = max(p["stage3"], p["stage2"] + 0.5)
    return p


def key(c) -> str:
    return f"trail x{c[0]} stages {c[1][0]}/{c[1][1]} rr x{c[2]}"


def main() -> None:
    entries = load_entries()
    print(f"live MR entries since {datetime.fromtimestamp(T0, TZ):%m-%d}: {len(entries)}", flush=True)
    by_sym = defaultdict(list)
    for t in entries:
        by_sym[t["symbol"]].append(t)
    klines = {}
    for sym, ts in sorted(by_sym.items()):
        hold = golden(sym)["max_hold_min"] * 60
        t1 = min(time.time(), max(x["open"] for x in ts) + hold + 120)
        klines[sym] = fetch_1m(sym, min(x["open"] for x in ts) - 120, t1)
        print(f"  {sym}: {len(ts)} trades, {len(klines[sym])} bars", file=sys.stderr, flush=True)

    res = {c: np.array([simulate(t, klines[t["symbol"]], params(t["symbol"], c)) - t["fee_r"] for t in entries])
           for c in COMBOS}
    first = np.array([t["open"] < SPLIT for t in entries])
    second = ~first
    sym = np.array([t["symbol"] for t in entries])
    actual = np.array([t["actual_R"] - t["fee_r"] for t in entries])
    base = res[BASE]
    print(f"\nfidelity: actual live net expR={actual.mean():+.3f} | replay baseline={base.mean():+.3f} "
          f"| corr(actual, replay)={np.corrcoef(actual, base)[0, 1]:+.2f}")

    table = sorted(COMBOS, key=lambda c: -res[c][first].mean())
    print(f"\n{'combo':34s} {'1st exp':>8s} {'win':>4s} | {'2nd exp':>8s} {'win':>4s} {'2nd diff':>9s} {'90%CI':>16s}")
    rng = np.random.default_rng(0)
    idx2 = np.flatnonzero(second)
    boot = rng.integers(0, len(idx2), size=(BOOT, len(idx2)))
    rows = {}
    for c in table:
        r = res[c]
        d = (r - base)[idx2]
        bd = d[boot].mean(1)
        lo, hi = np.quantile(bd, [0.05, 0.95])
        rows[c] = (d.mean(), lo, hi)
        mark = "  <- live" if c == BASE else ""
        print(f"{key(c):34s} {r[first].mean():+8.3f} {(r[first] > 0).mean() * 100:3.0f}% | {r[second].mean():+8.3f} "
              f"{(r[second] > 0).mean() * 100:3.0f}% {d.mean():+9.3f} [{lo:+.3f},{hi:+.3f}]{mark}")

    best = table[0] if table[0] != BASE else table[1]
    d = res[best] - base
    coins = sorted(set(sym[second]))
    cb = sum(1 for s in coins if d[second & (sym == s)].sum() > 0)
    wk = defaultdict(float)
    for i in idx2:
        wk[datetime.fromtimestamp(entries[i]["open"], TZ).strftime("W%W")] += d[i]
    wb = sum(1 for v in wk.values() if v > 0)
    m, lo, hi = rows[best]
    ok = m > 0 and lo > 0 and cb > len(coins) / 2 and wb > len(wk) / 2
    print(f"\nchosen on first half: {key(best)}")
    print(f"second half vs live: per-trade diff {m:+.3f} (90% CI {lo:+.3f}..{hi:+.3f}), coins better {cb}/{len(coins)}, "
          f"weeks better {wb}/{len(wk)} -> {'PASS' if ok else 'FAIL'}")
    (HERE / "report_replay_wf.json").write_text(json.dumps({
        "n": len(entries), "split": SPLIT, "chosen": key(best), "pass": bool(ok),
        "rows": {key(c): {"first": float(res[c][first].mean()), "second": float(res[c][second].mean()),
                          "diff2": rows[c][0], "ci90": [rows[c][1], rows[c][2]]} for c in COMBOS},
    }, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
