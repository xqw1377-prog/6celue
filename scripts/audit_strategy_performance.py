"""Read-only strategy performance audit.

Answers: what is the REAL win rate / PF / expectancy, which exit types cause
losses, and which entry gate rejects the most signals.

Usage:
    python scripts/audit_strategy_performance.py
    python scripts/audit_strategy_performance.py --days 30
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _f(d: dict, *keys, default=0.0) -> float:
    for k in keys:
        if k in d and d[k] is not None:
            try:
                return float(d[k])
            except Exception:
                continue
    return float(default)


def _s(d: dict, *keys, default="") -> str:
    for k in keys:
        v = d.get(k)
        if v:
            return str(v)
    return default


def is_sync(t: dict) -> bool:
    st = _s(t, "signal_type").upper()
    return "SYNC" in st or "HIST" in st


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=0, help="0 = all history")
    ap.add_argument("--state", type=str, default=str(ROOT / "state_live" / "state.json"))
    args = ap.parse_args()

    sp = Path(args.state)
    if not sp.exists():
        print(f"[ERROR] state not found: {sp}")
        return 1
    state = json.loads(sp.read_text(encoding="utf-8"))

    print("=" * 72)
    print("STATE STRUCTURE")
    print("=" * 72)
    print("top-level keys:", ", ".join(sorted(state.keys())))
    trades = list(state.get("trades") or [])
    print(f"trades: {len(trades)}")
    if trades:
        print("trade fields:", ", ".join(sorted(trades[-1].keys())))
        print("sample (last):")
        for k, v in sorted(trades[-1].items()):
            print(f"   {k} = {str(v)[:70]}")
    for key in ("open_signals", "signals", "execution_events"):
        arr = state.get(key)
        if isinstance(arr, list) and arr:
            print(f"\n{key}: {len(arr)} | fields: {', '.join(sorted(arr[-1].keys()))}")

    if not trades:
        print("\n[STOP] no trades to analyse")
        return 0

    cutoff = (time.time() - args.days * 86400) if args.days > 0 else 0.0

    def in_window(t: dict) -> bool:
        return _f(t, "closed_at", "close_ts", "exit_ts") >= cutoff

    win = [t for t in trades if in_window(t)]
    strat = [t for t in win if not is_sync(t)]
    sync = [t for t in win if is_sync(t)]

    print()
    print("=" * 72)
    print(f"TRADE COMPOSITION  (window: {'ALL' if args.days == 0 else str(args.days) + 'd'})")
    print("=" * 72)
    print(f"total={len(win)}  strategy={len(strat)}  sync/hist={len(sync)}")
    print("signal_type breakdown:")
    for st, n in Counter(_s(t, "signal_type", default="(empty)") for t in win).most_common():
        print(f"   {st:<28} {n}")

    def stats(rows: list[dict], label: str) -> None:
        if not rows:
            print(f"\n[{label}] no trades")
            return
        pnls = [_f(t, "pnl_usd") for t in rows]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]
        gross_w = sum(wins)
        gross_l = abs(sum(losses))
        pf = (gross_w / gross_l) if gross_l > 0 else float("inf")
        wr = len(wins) / len(rows) * 100 if rows else 0.0
        avg_w = (gross_w / len(wins)) if wins else 0.0
        avg_l = (gross_l / len(losses)) if losses else 0.0
        # max consecutive losses
        cl = mcl = 0
        for p in pnls:
            if p < 0:
                cl += 1
                mcl = max(mcl, cl)
            else:
                cl = 0
        print(f"\n[{label}]  n={len(rows)}")
        print(f"   WR={wr:.1f}%   PF={pf:.2f}   net={sum(pnls):+.2f}U")
        print(f"   avg_win=+{avg_w:.2f}U  avg_loss=-{avg_l:.2f}U  payoff={(avg_w/avg_l if avg_l else 0):.2f}")
        print(f"   expectancy={sum(pnls)/len(rows):+.3f}U/trade   max_consec_losses={mcl}")

    print()
    print("=" * 72)
    print("PERFORMANCE")
    print("=" * 72)
    stats(strat, "STRATEGY TRADES")
    stats(sync, "SYNC/HIST TRADES")
    stats(win, "ALL TRADES")

    # Exit reason analysis -- the key lever for WR/return
    print()
    print("=" * 72)
    print("EXIT REASON ANALYSIS (all trades in window)")
    print("=" * 72)
    by_exit: dict[str, list[float]] = defaultdict(list)
    for t in win:
        reason = _s(t, "exit_reason", "close_reason", "outcome", "exit_type", default="(unknown)")
        by_exit[reason].append(_f(t, "pnl_usd"))
    print(f"{'exit_reason':<30} {'n':>5} {'net U':>10} {'avg U':>9} {'win%':>7}")
    print("-" * 66)
    for reason, pl in sorted(by_exit.items(), key=lambda kv: sum(kv[1])):
        n = len(pl)
        w = sum(1 for p in pl if p > 0) / n * 100 if n else 0
        print(f"{reason[:29]:<30} {n:>5} {sum(pl):>+10.2f} {sum(pl)/n:>+9.2f} {w:>6.0f}%")

    # Per-coin
    print()
    print("=" * 72)
    print("PER-COIN (all trades in window)")
    print("=" * 72)
    per: dict[str, list[float]] = defaultdict(list)
    for t in win:
        per[_s(t, "symbol", default="?")].append(_f(t, "pnl_usd"))
    print(f"{'symbol':<12} {'n':>4} {'net U':>10} {'WR%':>6} {'PF':>7}")
    print("-" * 45)
    for sym, pl in sorted(per.items(), key=lambda kv: sum(kv[1])):
        n = len(pl)
        w = [p for p in pl if p > 0]
        l = abs(sum(p for p in pl if p < 0))
        pf = (sum(w) / l) if l > 0 else float("inf")
        print(f"{sym:<12} {n:>4} {sum(pl):>+10.2f} {len(w)/n*100:>5.0f}% {pf:>7.2f}")

    # Entry rejection reasons -> which gate blocks the most
    sigs = state.get("open_signals") or state.get("signals") or []
    if isinstance(sigs, list) and sigs:
        print()
        print("=" * 72)
        print("ENTRY SIGNAL OUTCOMES")
        print("=" * 72)
        st_c = Counter(_s(s, "status", "result", default="(none)") for s in sigs)
        for k, v in st_c.most_common():
            print(f"   {k:<24} {v}")
        rej = Counter()
        for s in sigs:
            r = _s(s, "reason", "reject_reason", "block_reason")
            if r:
                rej[r.split("(")[0].strip()[:56]] += 1
        if rej:
            print("\n   top reject reasons:")
            for k, v in rej.most_common(20):
                print(f"      {v:>5}  {k}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
