"""Out-of-sample check of two MR entry-filter candidates on live trades (read-only, no live effect).

Pre-registered 2026-10-20 from live MR 08-25..10-20 (641 trades). Thresholds and verdict rule are frozen
here; evaluate only trades opened after START. The filter inputs (omega, regime, side) are already in each
MR intent's evt_snapshot, so no engine-side shadow tag is needed.

    python analysis/mr_filter_shadow/evaluate.py
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
TZ = timezone(timedelta(hours=8))
START = datetime(2026, 10, 20, 15, 45, tzinfo=TZ).timestamp()
OMEGA_HIGH = 2.81
MIN_TRADES = 300
BOOT = 5000


def alignment(side: str, regime: str) -> str:
    if ("UP" in regime and side == "LONG") or ("DOWN" in regime and side == "SHORT"):
        return "WITH"
    if ("UP" in regime and side == "SHORT") or ("DOWN" in regime and side == "LONG"):
        return "AGAINST"
    return "NEUTRAL"


CANDIDATES = {
    "omega_high": lambda t: t["omega"] >= OMEGA_HIGH,
    "against_regime": lambda t: t["align"] == "AGAINST",
}


def load() -> list[dict]:
    state = ROOT / "state_live"
    intents = {
        it["client_order_id"]: it
        for it in json.loads((state / "order_intents.json").read_text(encoding="utf-8"))["intents"]
        if it.get("client_order_id")
    }
    seen, rows = set(), []
    for b in (state / "trades.jsonl").read_bytes().splitlines():
        try:
            r = json.loads(b.decode("utf-8"))
        except Exception:
            continue
        k = r.get("position_lifecycle_id") or r.get("signal_id")
        if k in seen or not r.get("closed_at") or float(r.get("opened_at") or 0) < START:
            continue
        seen.add(k)
        it = intents.get(r.get("open_client_order_id") or "")
        if not it or it.get("origin_engine") != "MR":
            continue
        ev = it.get("evt_snapshot") or {}
        e, sl = float(ev.get("entry_price") or r.get("entry_price") or 0), float(ev.get("stop_loss") or 0)
        risk = float(ev.get("risk_usd") or 0) or abs(e - sl) * float(r.get("quantity") or 0)
        if e <= 0 or sl <= 0 or risk <= 0:
            continue
        side = str(it.get("side") or "").upper()
        rows.append({
            "R": (float(r.get("pnl_usd") or 0) - abs(float(r.get("fee_usd") or 0))) / risk,
            "omega": float(ev.get("omega") or np.nan),
            "align": alignment(side, str(ev.get("regime") or "").upper()),
        })
    return rows


def main() -> None:
    rows = load()
    R = np.array([t["R"] for t in rows])
    n = len(R)
    print(f"MR trades opened since {datetime.fromtimestamp(START, TZ):%Y-%m-%d %H:%M}: n={n}"
          + (f" expR={R.mean():+.3f} win={(R > 0).mean() * 100:.0f}%" if n else ""))
    if n < MIN_TRADES:
        print(f"verdict: WAIT (need >= {MIN_TRADES} trades)")
    rng = np.random.default_rng(0)
    for name, rule in CANDIDATES.items():
        blocked = np.array([bool(rule(t)) for t in rows], dtype=bool)
        if not n or blocked.all() or not blocked.any():
            print(f"  {name:15s} blocked={int(blocked.sum())} kept={int((~blocked).sum())} (insufficient split)")
            continue
        gain = R[~blocked].mean() - R.mean()
        idx = rng.integers(0, n, size=(BOOT, n))
        Rb, Bb = R[idx], blocked[idx]
        kept_mean = np.where(~Bb, Rb, 0).sum(1) / np.maximum((~Bb).sum(1), 1)
        lo = float(np.quantile(kept_mean - Rb.mean(1), 0.05))
        ok = n >= MIN_TRADES and R[blocked].mean() < 0 and lo > 0
        print(f"  {name:15s} blocked n={blocked.sum():3d} expR={R[blocked].mean():+.3f} | kept n={(~blocked).sum():3d} "
              f"expR={R[~blocked].mean():+.3f} | gain={gain:+.3f} 90%CI_low={lo:+.3f} -> {'PASS' if ok else 'NOT YET'}")
    print("PASS = n>=300, blocked trades net-negative, and bootstrap 90% lower bound of per-trade gain > 0.")


if __name__ == "__main__":
    main()
