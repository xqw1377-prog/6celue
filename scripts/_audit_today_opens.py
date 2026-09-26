"""Audit today's opens/closes/PnL for quick-loss investigation."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

CST = timezone(timedelta(hours=8))
now = datetime.now(CST)
day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
ts0 = day0.timestamp()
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


def main():
    print("today_cst", day0.isoformat(), "ts0", ts0, "now", now.isoformat())
    trades = load_jsonl(root / "trades.jsonl")
    sigs = load_jsonl(root / "signals.jsonl")
    evs = load_jsonl(root / "execution_events.jsonl")

    opens = []
    for e in evs:
        ts = float(e.get("ts") or 0)
        if ts < ts0:
            continue
        if str(e.get("event") or "") == "ORDER_FILLED" and "market_open" in str(e.get("reason") or ""):
            opens.append(e)

    print("opens_today", len(opens))
    print("\n=== OPENS TODAY ===")
    for e in sorted(opens, key=lambda x: x.get("ts", 0)):
        dt = datetime.fromtimestamp(float(e["ts"]), CST).strftime("%H:%M:%S")
        print(
            f"{dt} {e.get('symbol'):12} {e.get('side'):5} "
            f"px={e.get('fill_price')} qty={e.get('fill_qty')} coid={e.get('client_order_id')}"
        )

    closed_today = []
    for t in trades:
        ca = float(t.get("closed_at") or t.get("timestamp") or 0)
        if ca >= ts0:
            closed_today.append(t)
    closed_today.sort(key=lambda t: float(t.get("closed_at") or 0))

    print("\n=== CLOSED TRADES TODAY ===")
    pnl_sum = 0.0
    win = lose = 0
    by_sym = defaultdict(lambda: {"n": 0, "pnl": 0.0, "wins": 0, "holds": []})
    by_reason = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    hold_buckets = Counter()
    for t in closed_today:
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
        reason = str(t.get("exit_reason") or t.get("outcome") or t.get("close_reason") or "")
        by_reason[reason]["n"] += 1
        by_reason[reason]["pnl"] += pnl
        ca = float(t.get("closed_at") or 0)
        op = float(t.get("opened_at") or 0)
        hold_m = (ca - op) / 60.0 if op > 0 else None
        if hold_m is not None:
            by_sym[sym]["holds"].append(hold_m)
            if hold_m < 5:
                hold_buckets["<5m"] += 1
            elif hold_m < 15:
                hold_buckets["5-15m"] += 1
            elif hold_m < 60:
                hold_buckets["15-60m"] += 1
            else:
                hold_buckets[">=60m"] += 1
        dt = datetime.fromtimestamp(ca, CST).strftime("%H:%M:%S")
        hold_s = f"{hold_m:.1f}m" if hold_m is not None else "?"
        print(
            f"{dt} {sym:12} {str(t.get('side') or ''):5} pnl={pnl:+.2f} hold={hold_s} "
            f"reason={reason} omega={t.get('omega_at_entry') or t.get('omega') or ''} "
            f"tier={t.get('signal_tier') or ''}"
        )

    print(f"\nCLOSED_SUMMARY n={len(closed_today)} win={win} lose={lose} pnl_sum={pnl_sum:+.2f}")
    print("HOLD_BUCKETS", dict(hold_buckets))
    print("BY_SYMBOL:")
    for sym, v in sorted(by_sym.items(), key=lambda kv: kv[1]["pnl"]):
        avg_h = sum(v["holds"]) / len(v["holds"]) if v["holds"] else 0
        print(f"  {sym:12} n={v['n']} pnl={v['pnl']:+.2f} wins={v['wins']} avg_hold={avg_h:.1f}m")
    print("BY_EXIT_REASON:")
    for r, v in sorted(by_reason.items(), key=lambda kv: kv[1]["pnl"]):
        print(f"  {v['n']:3} pnl={v['pnl']:+.2f}  {r}")

    # losing opens that closed fast
    print("\n=== FAST LOSERS (hold<30m & pnl<0) ===")
    fast = []
    for t in closed_today:
        pnl = float(t.get("pnl_usd") or t.get("pnl") or 0)
        ca = float(t.get("closed_at") or 0)
        op = float(t.get("opened_at") or 0)
        if op <= 0 or pnl >= 0:
            continue
        hold_m = (ca - op) / 60.0
        if hold_m < 30:
            fast.append((hold_m, pnl, t))
    fast.sort(key=lambda x: x[1])
    for hold_m, pnl, t in fast[:40]:
        dt = datetime.fromtimestamp(float(t.get("closed_at") or 0), CST).strftime("%H:%M:%S")
        print(
            f"{dt} {t.get('symbol'):12} {t.get('side'):5} pnl={pnl:+.2f} hold={hold_m:.1f}m "
            f"reason={t.get('exit_reason') or t.get('outcome') or ''} "
            f"entry={t.get('entry_price')} exit={t.get('exit_price') or t.get('close_price')} "
            f"omega={t.get('omega_at_entry') or t.get('omega')}"
        )
    print("fast_losers_n", len(fast), "fast_loser_pnl", sum(x[1] for x in fast))

    # match open fills with signal omega nearby
    print("\n=== OPEN QUALITY (signal near open) ===")
    todays_sigs = [s for s in sigs if float(s.get("timestamp") or 0) >= ts0]
    for e in sorted(opens, key=lambda x: x.get("ts", 0)):
        sym = str(e.get("symbol") or "")
        ts = float(e.get("ts") or 0)
        # find executed/cooldown signal within 30s
        best = None
        for s in todays_sigs:
            if str(s.get("symbol") or "") != sym:
                continue
            dts = abs(float(s.get("timestamp") or 0) - ts)
            if dts <= 60:
                if best is None or dts < best[0]:
                    best = (dts, s)
        omega = best[1].get("omega") if best else None
        action = best[1].get("action") if best else None
        reason = best[1].get("reject_reason") if best else None
        dt = datetime.fromtimestamp(ts, CST).strftime("%H:%M:%S")
        print(
            f"{dt} {sym:12} {e.get('side'):5} omega={omega} action={action} "
            f"sig_reason={reason}"
        )

    act = Counter()
    reasons = Counter()
    for s in todays_sigs:
        a = str(s.get("action") or "")
        act[a] += 1
        if a in ("rejected", "cooldown"):
            reasons[str(s.get("reject_reason") or "")[:100]] += 1
    print("\nSIGNAL_ACTIONS", dict(act))
    print("TOP_REJECT:")
    for r, c in reasons.most_common(25):
        print(f"  {c:4} {r}")

    # rotation closes today
    print("\n=== ROTATION / CAP EVENTS ===")
    for s in todays_sigs:
        rr = str(s.get("reject_reason") or "")
        if "Rotation" in rr or "CAP_" in rr or "MaxTotal" in rr or "MaxSame" in rr:
            dt = datetime.fromtimestamp(float(s.get("timestamp") or 0), CST).strftime("%H:%M:%S")
            print(f"{dt} {s.get('symbol'):12} {s.get('action'):10} {rr}")

    state = json.loads((root / "state.json").read_text(encoding="utf-8"))
    bal = state.get("balance") or {}
    print("\n=== ACCOUNT NOW ===")
    for k in ("total_balance", "available_balance", "margin_used", "unrealized_pnl", "initial_balance"):
        print(f"  {k}: {bal.get(k)}")
    init = float(bal.get("initial_balance") or 0)
    tot = float(bal.get("total_balance") or 0)
    upnl = float(bal.get("unrealized_pnl") or 0)
    if init > 0:
        print(f"  wallet_vs_init: {tot - init:+.2f}")
        print(f"  equity_vs_init: {(tot + upnl) - init:+.2f}")

    # dump json summary for canvas
    summary = {
        "day": day0.isoformat(),
        "opens_n": len(opens),
        "closed_n": len(closed_today),
        "win": win,
        "lose": lose,
        "pnl_sum": pnl_sum,
        "hold_buckets": dict(hold_buckets),
        "by_sym": {k: {"n": v["n"], "pnl": v["pnl"], "wins": v["wins"]} for k, v in by_sym.items()},
        "by_reason": {k: dict(v) for k, v in by_reason.items()},
        "fast_losers_n": len(fast),
        "fast_loser_pnl": sum(x[1] for x in fast),
        "opens": [
            {
                "ts": e.get("ts"),
                "symbol": e.get("symbol"),
                "side": e.get("side"),
                "px": e.get("fill_price"),
                "qty": e.get("fill_qty"),
            }
            for e in sorted(opens, key=lambda x: x.get("ts", 0))
        ],
        "closed": [
            {
                "ts": t.get("closed_at"),
                "symbol": t.get("symbol"),
                "side": t.get("side"),
                "pnl": float(t.get("pnl_usd") or t.get("pnl") or 0),
                "hold_m": (
                    (float(t.get("closed_at") or 0) - float(t.get("opened_at") or 0)) / 60.0
                    if float(t.get("opened_at") or 0) > 0
                    else None
                ),
                "reason": t.get("exit_reason") or t.get("outcome") or t.get("close_reason") or "",
                "omega": t.get("omega_at_entry") or t.get("omega"),
                "entry": t.get("entry_price"),
                "exit": t.get("exit_price") or t.get("close_price"),
            }
            for t in closed_today
        ],
        "balance": bal,
    }
    out = root / "audit_today_opens.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nWROTE", out)


if __name__ == "__main__":
    main()
