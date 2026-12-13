"""Offline: MR exit-ladder variants on real live MR entries, 1m public klines.

Entries (symbol, side, fill price, initial stop, open time) come from live
trades.jsonl joined to order_intents.json. Every variant starts from the same
entry and only changes how the protective stop moves. Strategy-side exits
(V5C) and manual closes are not modelled; the "actual" column is what live did.

Within a 1m bar the stop is checked against the stop from the previous bar
before the bar's extreme updates best_r (same order as engine/backtest.py).
"""
from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import requests

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / "state_live"
CACHE = Path(__file__).resolve().parent / "klines_1m"
TZ = timezone(timedelta(hours=8))
FEE_SIDE = 0.0005
START = datetime(2026, 9, 28, tzinfo=TZ).timestamp()


def golden(symbol: str) -> dict:
    coin = symbol[:-4].lower() if symbol.endswith("USDT") else symbol.lower()
    p = ROOT / "config" / "strategies" / f"{coin}02_golden.json"
    ex = json.loads(p.read_text(encoding="utf-8")).get("exit_rules", {})
    return {
        "trail_step": float(ex.get("trailing_step") or 0.2),
        "stage1": float(ex.get("stage1_roi") or 0.5),
        "stage2": float(ex.get("stage2_roi") or 1.0),
        "stage3": float(ex.get("stage3_roi") or 2.0),
        "max_rr": float(ex.get("max_rr") or 3.0),
        "max_hold_min": int(ex.get("max_hold_bars") or 2400) * 3,
    }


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
        if k in seen or not r.get("closed_at"):
            continue
        seen.add(k)
        it = intents.get(r.get("open_client_order_id") or "")
        if not it or it.get("origin_engine") != "MR":
            continue
        ev = it.get("evt_snapshot") or {}
        e, x, sl = float(r.get("entry_price") or 0), float(r.get("exit_price") or 0), float(ev.get("stop_loss") or 0)
        o = float(r.get("opened_at") or 0)
        if e <= 0 or sl <= 0 or o < START or abs(e - sl) <= 0:
            continue
        side = 1 if it.get("side") == "LONG" else -1
        if (side == 1 and sl >= e) or (side == -1 and sl <= e):
            continue
        out.append({
            "symbol": r["symbol"], "side": side, "entry": e, "stop": sl, "open": o,
            "close": float(r["closed_at"]), "actual_R": side * (x - e) / abs(e - sl) if x > 0 else 0.0,
            "net_usd": float(r.get("pnl_usd") or 0) - abs(float(r.get("fee_usd") or 0)),
        })
    out.sort(key=lambda t: t["open"])
    return out


def fetch_1m(symbol: str, t0: float, t1: float) -> np.ndarray:
    """Columns: open_ms, high, low, close. Cached per symbol, extended on demand."""
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / f"{symbol}.npy"
    have = np.load(f) if f.exists() else np.empty((0, 4))
    need0, need1 = int(t0 * 1000), int(t1 * 1000)
    if len(have) and have[0, 0] <= need0 and have[-1, 0] >= min(need1, (time.time() - 120) * 1000):
        return have
    rows, cur = [], need0
    if len(have) and have[0, 0] <= need0:
        cur = int(have[-1, 0]) + 60_000
    while cur < need1:
        for attempt in range(5):
            try:
                resp = requests.get(
                    "https://fapi.binance.com/fapi/v1/klines",
                    params={"symbol": symbol, "interval": "1m", "startTime": cur, "limit": 1500},
                    timeout=15,
                )
                resp.raise_for_status()
                data = resp.json()
                break
            except Exception as e:
                if attempt == 4:
                    raise
                print(f"  retry {symbol} {e}", file=sys.stderr)
                time.sleep(2 + attempt * 2)
        if not data:
            break
        rows.extend((float(k[0]), float(k[2]), float(k[3]), float(k[4])) for k in data)
        cur = int(data[-1][0]) + 60_000
        time.sleep(0.12)
        if len(data) < 1500:
            break
    arr = np.asarray(rows, dtype=np.float64) if rows else np.empty((0, 4))
    if len(have):
        arr = np.concatenate([have, arr])
        _, idx = np.unique(arr[:, 0], return_index=True)
        arr = arr[idx]
    np.save(f, arr)
    return arr


@dataclass(frozen=True)
class Variant:
    name: str
    trail_mult: float = 1.0       # giveback = trail_step * mult
    trail_from: float = 0.0       # trail rung active once best_r >= max(trail_step*mult, trail_from)
    trail_on: bool = True
    stages_on: bool = True
    live_elif: bool = False       # engine/trader.py: one exclusive rung per update, tighten-only


VARIANTS = [
    Variant("L_live_elif", live_elif=True),
    Variant("A_current"),
    Variant("B_trail_x2", trail_mult=2.0),
    Variant("C_trail_from_0.5R", trail_from=0.5),
    Variant("D_trail_from_1.0R", trail_from=1.0),
    Variant("E_stages_only", trail_on=False),
    Variant("F_initial_stop_only", trail_on=False, stages_on=False),
]


def simulate(t: dict, k: np.ndarray, p: dict, v: Variant) -> tuple[float, str, float]:
    ep, sd, side = t["entry"], abs(t["entry"] - t["stop"]), t["side"]
    tsl = t["stop"]
    best = 0.0
    start_ms = t["open"] * 1000
    i0 = int(np.searchsorted(k[:, 0], start_ms - 60_000, side="right"))
    end_ms = start_ms + p["max_hold_min"] * 60_000
    give = p["trail_step"] * v.trail_mult
    act = max(give, v.trail_from)
    for i in range(i0, len(k)):
        ts, hi, lo, cl = k[i]
        if ts > end_ms:
            return side * (cl - ep) / sd, "TIMEOUT", best
        if (side == 1 and lo <= tsl) or (side == -1 and hi >= tsl):
            return side * (tsl - ep) / sd, "TRAIL" if best >= min(act, p["stage1"]) else "STOP", best
        fav = (hi - ep) / sd if side == 1 else (ep - lo) / sd
        cr_close = side * (cl - ep) / sd
        best = max(best, fav)
        if best >= p["max_rr"]:
            return p["max_rr"], "MAX_RR", best
        if v.live_elif:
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
            continue
        if v.stages_on:
            if best >= p["stage3"]:
                dd = 0.10 if best >= 3.0 else 0.30
                if cr_close <= best * (1 - dd):
                    return cr_close, "STAGE3_DD", best
            lock = 0.5 if best >= p["stage2"] else (0.0 if best >= p["stage1"] else None)
            if lock is not None:
                cand = ep + side * lock * sd
                tsl = max(tsl, cand) if side == 1 else min(tsl, cand)
        if v.trail_on and best >= act:
            cand = ep + side * (best - give) * sd
            tsl = max(tsl, cand) if side == 1 else min(tsl, cand)
    cl = k[-1, 3] if len(k) else ep
    return side * (cl - ep) / sd, "OPEN_AT_END", best


def main() -> None:
    entries = load_entries()
    print(f"MR entries since 09-28: {len(entries)}")
    by_sym: dict[str, list[dict]] = {}
    for t in entries:
        by_sym.setdefault(t["symbol"], []).append(t)
    klines = {}
    for sym, ts in sorted(by_sym.items()):
        p = golden(sym)
        t0 = min(x["open"] for x in ts) - 120
        t1 = min(time.time(), max(x["open"] for x in ts) + p["max_hold_min"] * 60 + 120)
        klines[sym] = fetch_1m(sym, t0, t1)
        print(f"  {sym}: {len(ts)} trades, {len(klines[sym])} bars", file=sys.stderr)

    rows = []
    for t in entries:
        p = golden(t["symbol"])
        k = klines[t["symbol"]]
        fee_r = 2 * FEE_SIDE * t["entry"] / abs(t["entry"] - t["stop"])
        res = {"t": t, "fee_r": fee_r}
        for v in VARIANTS:
            r, why, best = simulate(t, k, p, v)
            res[v.name] = (r - fee_r, why, best)
        rows.append(res)

    periods = [
        ("all 09/28+", START),
        ("10/05+", datetime(2026, 10, 5, tzinfo=TZ).timestamp()),
        ("10/12+", datetime(2026, 10, 12, tzinfo=TZ).timestamp()),
        ("10/17 22:38+", datetime(2026, 10, 17, 22, 38, tzinfo=TZ).timestamp()),
    ]
    report = {"n": len(rows), "fee_side": FEE_SIDE, "periods": {}}
    print(f"\n{'variant':22s} " + " ".join(f"{n:>26s}" for n, _ in periods))
    print(f"{'':22s} " + " ".join(f"{'n  expR  win%  scratch%':>26s}" for _ in periods))
    actual_line = []
    for n, t0 in periods:
        sub = [r for r in rows if r["t"]["open"] >= t0]
        ar = [r["t"]["actual_R"] - r["fee_r"] for r in sub]
        actual_line.append(f"{len(sub):3d} {np.mean(ar):+6.3f} {np.mean([x > 0 for x in ar]) * 100:5.1f} {np.mean([abs(x) < 0.1 for x in ar]) * 100:8.1f}")
    print(f"{'actual(live)':22s} " + " ".join(f"{s:>26s}" for s in actual_line))
    for v in VARIANTS:
        line = []
        for n, t0 in periods:
            sub = [r[v.name][0] for r in rows if r["t"]["open"] >= t0]
            line.append(f"{len(sub):3d} {np.mean(sub):+6.3f} {np.mean([x > 0 for x in sub]) * 100:5.1f} {np.mean([abs(x) < 0.1 for x in sub]) * 100:8.1f}")
            report["periods"].setdefault(n, {})[v.name] = {
                "n": len(sub), "exp_r": float(np.mean(sub)), "win": float(np.mean([x > 0 for x in sub])),
                "sum_r": float(np.sum(sub)),
            }
        print(f"{v.name:22s} " + " ".join(f"{s:>26s}" for s in line))

    print("\n== exit reasons (all) ==")
    for v in VARIANTS:
        c: dict[str, int] = {}
        for r in rows:
            c[r[v.name][1]] = c.get(r[v.name][1], 0) + 1
        print(f"{v.name:22s}", c)

    print("\n== weekly sum R ==")
    wk: dict[str, dict[str, float]] = {}
    for r in rows:
        w = datetime.fromtimestamp(r["t"]["open"], TZ).strftime("W%W")
        d = wk.setdefault(w, {"n": 0, "actual": 0.0})
        d["n"] += 1
        d["actual"] += r["t"]["actual_R"] - r["fee_r"]
        for v in VARIANTS:
            d[v.name] = d.get(v.name, 0.0) + r[v.name][0]
    for w in sorted(wk):
        d = wk[w]
        print(w, f"n={int(d['n']):3d}", f"actual={d['actual']:+6.2f}", " ".join(f"{v.name[:2]}={d[v.name]:+6.2f}" for v in VARIANTS))
    report["weekly"] = wk
    (Path(__file__).resolve().parent / "report_mr_trail.json").write_text(json.dumps(report, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
