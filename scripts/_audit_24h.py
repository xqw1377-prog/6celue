"""Audit last 24h opens/closes/PnL."""
from __future__ import annotations

import json
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

CST = timezone(timedelta(hours=8))
now = time.time()
ts0 = now - 24 * 3600
root = Path("state_live")


def load_jsonl(p: Path):
    rows = []
    if not p.exists():
        return rows
    with p.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                pass
    return rows


def fmt(ts: float) -> str:
    return datetime.fromtimestamp(ts, CST).strftime("%m-%d %H:%M:%S")


def main():
    print("window", fmt(ts0), "->", fmt(now), "now_ts", now)
    trades = load_jsonl(root / "trades.jsonl")
    sigs = load_jsonl(root / "signals.jsonl")
    evs = load_jsonl(root / "execution_events.jsonl")

    opens = [
        e
        for e in evs
        if float(e.get("ts") or 0) >= ts0
        and str(e.get("event") or "") == "ORDER_FILLED"
        and "market_open" in str(e.get("reason") or "")
    ]
    closed = []
    for t in trades:
        ca = float(t.get("closed_at") or t.get("timestamp") or 0)
        if ca >= ts0:
            closed.append(t)
    closed.sort(key=lambda t: float(t.get("closed_at") or 0))

    pnl_sum = 0.0
    win = lose = 0
    by_sym = defaultdict(lambda: {"n": 0, "pnl": 0.0, "wins": 0, "loss_n": 0})
    by_reason = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    by_hour = defaultdict(lambda: {"n": 0, "pnl": 0.0, "opens": 0})
    hold_buckets = Counter()
    fast_loss = []

    print("\n=== CLOSED 24H ===")
    for t in closed:
        pnl = float(t.get("pnl_usd") or t.get("pnl") or 0)
        pnl_sum += pnl
        if pnl >= 0:
            win += 1
        else:
            lose += 1
        sym = str(t.get("symbol") or "")
        by_sym[sym]["n"] += 1
        by_sym[sym]["pnl"] += pnl
        if pnl >= 0:
            by_sym[sym]["wins"] += 1
        else:
            by_sym[sym]["loss_n"] += 1
        reason = str(t.get("exit_reason") or t.get("outcome") or t.get("close_reason") or "")
        by_reason[reason]["n"] += 1
        by_reason[reason]["pnl"] += pnl
        ca = float(t.get("closed_at") or 0)
        op = float(t.get("opened_at") or 0)
        hold_m = (ca - op) / 60.0 if op > 0 else None
        hr = datetime.fromtimestamp(ca, CST).strftime("%H")
        by_hour[hr]["n"] += 1
        by_hour[hr]["pnl"] += pnl
        if hold_m is not None:
            if hold_m < 5:
                hold_buckets["<5m"] += 1
            elif hold_m < 15:
                hold_buckets["5-15m"] += 1
            elif hold_m < 60:
                hold_buckets["15-60m"] += 1
            else:
                hold_buckets[">=60m"] += 1
            if hold_m < 30 and pnl < 0:
                fast_loss.append((pnl, hold_m, t))
        print(
            f"{fmt(ca)} {sym:12} {str(t.get('side') or ''):5} pnl={pnl:+.2f} "
            f"hold={(f'{hold_m:.1f}m' if hold_m is not None else '?')} "
            f"reason={reason} omega={t.get('omega_at_entry') or t.get('omega') or ''}"
        )

    for e in opens:
        hr = datetime.fromtimestamp(float(e["ts"]), CST).strftime("%H")
        by_hour[hr]["opens"] += 1

    print(f"\nSUMMARY opens={len(opens)} closed={len(closed)} win={win} lose={lose} pnl={pnl_sum:+.2f}")
    print("HOLD", dict(hold_buckets))
    if win or lose:
        wins = [float(t.get("pnl_usd") or t.get("pnl") or 0) for t in closed if float(t.get("pnl_usd") or t.get("pnl") or 0) >= 0]
        losses = [float(t.get("pnl_usd") or t.get("pnl") or 0) for t in closed if float(t.get("pnl_usd") or t.get("pnl") or 0) < 0]
        print(
            "avg_win",
            (sum(wins) / len(wins) if wins else 0),
            "avg_loss",
            (sum(losses) / len(losses) if losses else 0),
            "expectancy",
            (pnl_sum / len(closed) if closed else 0),
        )

    print("\nBY_SYMBOL worst->best")
    for sym, v in sorted(by_sym.items(), key=lambda kv: kv[1]["pnl"]):
        print(f"  {sym:12} n={v['n']} w/l={v['wins']}/{v['loss_n']} pnl={v['pnl']:+.2f}")

    print("\nBY_REASON")
    for r, v in sorted(by_reason.items(), key=lambda kv: kv[1]["pnl"]):
        print(f"  {v['n']:3} pnl={v['pnl']:+.2f}  {r}")

    print("\nBY_HOUR")
    for hr in sorted(by_hour.keys()):
        v = by_hour[hr]
        print(f"  {hr}:00 opens={v['opens']:3} closed={v['n']:3} pnl={v['pnl']:+.2f}")

    fast_loss.sort(key=lambda x: x[0])
    print(f"\nFAST_LOSERS n={len(fast_loss)} pnl={sum(x[0] for x in fast_loss):+.2f}")
    for pnl, hold_m, t in fast_loss[:30]:
        print(
            f"  {fmt(float(t.get('closed_at') or 0))} {t.get('symbol'):12} "
            f"pnl={pnl:+.2f} hold={hold_m:.1f}m reason={t.get('exit_reason') or t.get('outcome')}"
        )

    # largest absolute losses
    print("\nTOP_LOSSES")
    for t in sorted(closed, key=lambda x: float(x.get("pnl_usd") or x.get("pnl") or 0))[:15]:
        pnl = float(t.get("pnl_usd") or t.get("pnl") or 0)
        print(f"  {fmt(float(t.get('closed_at') or 0))} {t.get('symbol'):12} {pnl:+.2f} {t.get('exit_reason') or t.get('outcome')}")

    # reopen
    print("\nREOPEN")
    for s, n in Counter(str(e.get("symbol")) for e in opens).most_common(15):
        print(f"  {s:12} {n}")

    # rotation
    rot = Counter()
    keep_kill = 0
    for s in sigs:
        if float(s.get("timestamp") or 0) < ts0:
            continue
        rr = str(s.get("reject_reason") or "")
        if "RotationClose" in rr:
            rot["RotationClose"] += 1
            if ":KEEP:" in rr:
                keep_kill += 1
        elif rr.startswith("MaxTotal"):
            rot["MaxTotal"] += 1
        elif "RotationDenied" in rr:
            rot["RotationDenied"] += 1
        elif "RotationBusy" in rr:
            rot["RotationBusy"] += 1
    print("\nROTATION", dict(rot), "KEEP_killed", keep_kill)

    # equity / balance path
    snaps = load_jsonl(root / "equity_snapshots.jsonl")
    snaps24 = [s for s in snaps if float(s.get("ts") or 0) >= ts0]
    if snaps24:
        snaps24.sort(key=lambda s: float(s.get("ts") or 0))
        first, last = snaps24[0], snaps24[-1]
        eq0 = float(first.get("equity") or (float(first.get("wallet") or 0) + float(first.get("upnl") or 0)))
        eq1 = float(last.get("equity") or (float(last.get("wallet") or 0) + float(last.get("upnl") or 0)))
        w0 = float(first.get("wallet") or 0)
        w1 = float(last.get("wallet") or 0)
        print("\nEQUITY_SNAP")
        print(f"  first {fmt(float(first['ts']))} wallet={w0:.2f} equity={eq0:.2f}")
        print(f"  last  {fmt(float(last['ts']))} wallet={w1:.2f} equity={eq1:.2f}")
        print(f"  d_wallet={w1-w0:+.2f} d_equity={eq1-eq0:+.2f} n_snaps={len(snaps24)}")

    state = json.loads((root / "state.json").read_text(encoding="utf-8"))
    bal = state.get("balance") or {}
    print("\nBALANCE_NOW", {k: bal.get(k) for k in ("total_balance", "available_balance", "margin_used", "unrealized_pnl", "initial_balance")})
    ex = state.get("exchange_positions") or {}
    upnl = 0.0
    print("OPEN_NOW")
    for k, v in ex.items():
        q = float(v.get("quantity") or 0)
        if abs(q) < 1e-12:
            continue
        u = float(v.get("unrealized_pnl") or 0)
        upnl += u
        print(f"  {k} {v.get('side')} upnl={u:+.2f} entry={v.get('entry_price')}")
    print("upnl_sum", upnl)

    # side bias opens
    print("OPEN_SIDE", dict(Counter(str(e.get("side")) for e in opens)))

    summary = {
        "window_start": ts0,
        "window_end": now,
        "opens_n": len(opens),
        "closed_n": len(closed),
        "win": win,
        "lose": lose,
        "pnl_sum": pnl_sum,
        "hold_buckets": dict(hold_buckets),
        "by_sym": {k: dict(v) for k, v in by_sym.items()},
        "by_reason": {k: dict(v) for k, v in by_reason.items()},
        "by_hour": {k: dict(v) for k, v in by_hour.items()},
        "fast_loss_n": len(fast_loss),
        "fast_loss_pnl": sum(x[0] for x in fast_loss),
        "reopen": Counter(str(e.get("symbol")) for e in opens).most_common(20),
        "rotation": dict(rot),
        "keep_killed": keep_kill,
        "balance": bal,
        "closed": [
            {
                "ts": float(t.get("closed_at") or 0),
                "symbol": t.get("symbol"),
                "side": t.get("side"),
                "pnl": float(t.get("pnl_usd") or t.get("pnl") or 0),
                "hold_m": (
                    (float(t.get("closed_at") or 0) - float(t.get("opened_at") or 0)) / 60.0
                    if float(t.get("opened_at") or 0) > 0
                    else None
                ),
                "reason": t.get("exit_reason") or t.get("outcome") or "",
                "omega": t.get("omega_at_entry") or t.get("omega"),
            }
            for t in closed
        ],
        "opens": [
            {"ts": e.get("ts"), "symbol": e.get("symbol"), "side": e.get("side"), "px": e.get("fill_price"), "qty": e.get("fill_qty")}
            for e in sorted(opens, key=lambda x: float(x.get("ts") or 0))
        ],
        "equity": {
            "first": snaps24[0] if snaps24 else None,
            "last": snaps24[-1] if snaps24 else None,
            "n": len(snaps24),
        },
    }
    out = root / "audit_24h.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nWROTE", out)


if __name__ == "__main__":
    main()
