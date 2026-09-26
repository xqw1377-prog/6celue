"""Signal quality + bleed-source audit.

Answers:
  1. Where is equity actually going, if closed strategy trades are few?
  2. How many signals fire, and which gate kills them (signal funnel)?
  3. Are the P0 execution bugs still live?
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict
from pathlib import Path

SD = Path(__file__).resolve().parent.parent / "state_live"


def norm_ts(v) -> float:
    try:
        t = float(v or 0)
    except Exception:
        return 0.0
    return t / 1000.0 if t > 1e11 else t


def stream(name: str, since: float, ts_key: str = "ts"):
    p = SD / name
    if not p.exists():
        return
    with p.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            t = norm_ts(d.get(ts_key))
            if t >= since:
                d["_ts"] = t
                yield d


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=4)
    args = ap.parse_args()
    since = time.time() - args.days * 86400
    ago = lambda t: f"{(time.time() - t) / 3600:.1f}h ago"

    st = json.loads((SD / "state.json").read_text(encoding="utf-8"))

    # ---------- 1. open positions: the suspected bleed ----------
    print("=" * 80)
    print("OPEN POSITIONS (state.json agents)")
    print("=" * 80)
    bal = st.get("balance") or {}
    print(f"total={bal.get('total_balance'):.2f}  avail={bal.get('available_balance'):.2f}  "
          f"margin_used={bal.get('margin_used'):.2f}  upnl={bal.get('unrealized_pnl'):.2f}")
    print(f"last_update={time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(norm_ts(st.get('last_update'))))}")

    agents = st.get("agents") or {}
    openp = []
    for sym, a in agents.items():
        if a.get("position_open"):
            openp.append((sym, a))
    print(f"\nopen positions: {len(openp)}")
    tot_u = 0.0
    if openp:
        print(f"{'symbol':<12}{'side':<7}{'entry':>12}{'price':>12}{'qty':>12}{'upnl':>10}{'margin':>10}{'lev':>5}")
        print("-" * 80)
        for sym, a in sorted(openp, key=lambda kv: float(kv[1].get("position_pnl") or 0)):
            u = float(a.get("position_pnl") or 0)
            tot_u += u
            print(f"{sym:<12}{str(a.get('position_side')):<7}{float(a.get('position_entry') or 0):>12.6g}"
                  f"{float(a.get('price') or 0):>12.6g}{float(a.get('position_qty') or 0):>12.6g}"
                  f"{u:>10.2f}{float(a.get('margin_used') or 0):>10.2f}{a.get('leverage', '-'):>5}")
        print(f"{'TOTAL':<12}{'':<7}{'':>12}{'':>12}{'':>12}{tot_u:>10.2f}")

    # exchange positions (truth)
    ex = st.get("exchange_positions") or {}
    print(f"\nexchange_positions reported: {len(ex)}")
    if isinstance(ex, dict) and ex:
        for k, v in list(ex.items())[:20]:
            if isinstance(v, dict):
                print(f"   {k:<12} {json.dumps(v, ensure_ascii=False)[:150]}")

    # ---------- 2. realised vs unrealised reconciliation ----------
    print()
    print("=" * 80)
    print(f"BLEED RECONCILIATION (last {args.days}d)")
    print("=" * 80)
    eq = sorted(stream("equity_snapshots.jsonl", since), key=lambda d: d["_ts"])
    if eq:
        e0, e1 = float(eq[0].get("equity") or 0), float(eq[-1].get("equity") or 0)
        w0, w1 = float(eq[0].get("wallet") or 0), float(eq[-1].get("wallet") or 0)
        u0, u1 = float(eq[0].get("upnl") or 0), float(eq[-1].get("upnl") or 0)
        print(f"equity : {e0:>10.2f} -> {e1:>10.2f}   delta={e1 - e0:>+9.2f}")
        print(f"wallet : {w0:>10.2f} -> {w1:>10.2f}   delta={w1 - w0:>+9.2f}   <- REALISED (fees+pnl+funding)")
        print(f"upnl   : {u0:>10.2f} -> {u1:>10.2f}   delta={u1 - u0:>+9.2f}   <- open position marks")
        print("\n=> realised wallet drop is the real bleed; compare with closed-trade count below")

    exits = list(stream("exit_audit.jsonl", since, "exit_ts"))
    print(f"\nstrategy exits recorded (exit_audit): {len(exits)}")
    for d in exits:
        print(f"   {time.strftime('%m-%d %H:%M', time.localtime(d['_ts']))}  {d.get('coin'):<6}"
              f"{str(d.get('side')):<6} {str(d.get('exit_reason')):<14} pnl_r={float(d.get('pnl_r') or 0):>+7.4f}"
              f"  hold={d.get('hold_bars')}")

    # ---------- 3. execution funnel ----------
    print()
    print("=" * 80)
    print(f"EXECUTION FUNNEL (last {args.days}d)")
    print("=" * 80)
    ev = Counter()
    gate = Counter()
    fail = Counter()
    closed = []
    for d in stream("execution_events.jsonl", since):
        e = str(d.get("event") or "")
        ev[e] += 1
        reason = str(d.get("reason") or "").split("|")[0].strip()[:72]
        if e == "GATE_BLOCKED":
            gate[reason] += 1
        elif e == "ORDER_FAILED":
            fail[reason] += 1
        elif e in ("POSITION_CLOSED", "ORDER_FILLED"):
            closed.append(d)
    for k, v in ev.most_common(20):
        print(f"   {k:<28} {v}")

    print(f"\nGATE_BLOCKED reasons (top 20):")
    for k, v in gate.most_common(20):
        print(f"   {v:>6}  {k}")

    print(f"\nORDER_FAILED reasons:")
    if not fail:
        print("   (none)  <- P0 order bugs appear FIXED")
    for k, v in fail.most_common(15):
        print(f"   {v:>6}  {k}")

    # ---------- 4. signal funnel ----------
    print()
    print("=" * 80)
    print(f"SIGNAL FUNNEL (signals.jsonl, last {args.days}d)")
    print("=" * 80)
    sigs = list(stream("signals.jsonl", since, "timestamp"))
    print(f"total signal records: {len(sigs)}")
    print("\nby action:")
    for k, v in Counter(str(s.get("action") or "?") for s in sigs).most_common():
        print(f"   {k:<22} {v}")
    print("\nby tier:")
    for k, v in Counter(str(s.get("signal_tier") or "?") for s in sigs).most_common():
        print(f"   {k:<22} {v}")
    print("\ntop reject_reason:")
    for k, v in Counter(str(s.get("reject_reason") or "(none)").split("(")[0].strip()[:60]
                        for s in sigs).most_common(20):
        print(f"   {v:>6}  {k}")
    print("\nunique symbols producing signals:",
          len({str(s.get("symbol")) for s in sigs}))

    # ---------- 5. per-agent reject reason snapshot ----------
    print()
    print("=" * 80)
    print("CURRENT PER-AGENT STATE")
    print("=" * 80)
    print(f"{'symbol':<12}{'ready':<7}{'omega':>9}{'trades':>8}{'wins':>6}{'cSL':>5}  last_reject")
    print("-" * 80)
    for sym, a in sorted(agents.items()):
        print(f"{sym:<12}{str(a.get('ready')):<7}{float(a.get('omega') or 0):>9.3f}"
              f"{int(a.get('total_trades') or 0):>8}{int(a.get('winning_trades') or 0):>6}"
              f"{int(a.get('consecutive_sl') or 0):>5}  {str(a.get('last_reject_reason') or '')[:34]}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
