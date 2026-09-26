"""Strategy edge audit: where win-rate and return are actually lost.

Read-only. Consumes state_live audit streams:
  exit_audit_live.jsonl -> WR / R-distribution by exit reason (real live only)
  equity_snapshots.jsonl-> realised equity curve, drawdown
  audit_24h.json        -> gross pnl vs fee drag

Usage:
    python scripts/audit_strategy_edge.py
    python scripts/audit_strategy_edge.py --days 7
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SD = ROOT / "state_live"


def load_jsonl(p: Path, since_ts: float = 0.0, ts_key: str = "exit_ts"):
    out = []
    if not p.exists():
        return out
    with p.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            if since_ts:
                ts = float(d.get(ts_key) or 0.0)
                if ts > 1e11:
                    ts /= 1000.0
                if ts < since_ts:
                    continue
            out.append(d)
    return out


def pct(a: int, b: int) -> float:
    return (a / b * 100.0) if b else 0.0


def bucket_hold(hb: int) -> str:
    if hb <= 1:
        return "0-1 bar (<=3m)"
    if hb <= 5:
        return "2-5 bars (<=15m)"
    if hb <= 20:
        return "6-20 bars (<=1h)"
    if hb <= 100:
        return "21-100 bars (<=5h)"
    return ">100 bars (>5h)"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=0, help="0 = all history")
    args = ap.parse_args()
    since = (time.time() - args.days * 86400) if args.days > 0 else 0.0
    label = "ALL" if args.days == 0 else f"last {args.days}d"

    # ---------- runtime context ----------
    env = {}
    try:
        env = json.loads((SD / "run_env.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    fee_rate = float(env.get("fee_rate") or 0.0004)
    lev = float(env.get("leverage") or 0.0)
    print("=" * 74)
    print("RUNTIME CONTEXT")
    print("=" * 74)
    print(f"exchange={env.get('exchange')}  leverage={lev:g}x  fee_rate={fee_rate:.4%}  "
          f"slippage={float(env.get('slippage') or 0):.4%}")
    print(f"risk_usd={env.get('risk_usd')}  symbols={len(env.get('symbols') or [])}")
    rt_cost = 2 * fee_rate + 2 * float(env.get("slippage") or 0.0)
    print(f"\nround-trip cost on NOTIONAL : {rt_cost:.4%}")
    if lev > 0:
        print(f"round-trip cost on MARGIN   : {rt_cost * lev:.2%}   <-- at {lev:g}x leverage")
        print(f"  => price must move {rt_cost:.4%} just to break even on every trade")

    # ---------- equity curve ----------
    eq = load_jsonl(SD / "equity_snapshots.jsonl", since, "ts")
    print()
    print("=" * 74)
    print(f"EQUITY CURVE ({label})")
    print("=" * 74)
    if eq:
        eq.sort(key=lambda d: float(d.get("ts") or 0))
        e0, e1 = float(eq[0].get("equity") or 0), float(eq[-1].get("equity") or 0)
        t0 = time.strftime("%Y-%m-%d", time.localtime(float(eq[0]["ts"])))
        t1 = time.strftime("%Y-%m-%d", time.localtime(float(eq[-1]["ts"])))
        peak = -1e18
        mdd = 0.0
        for d in eq:
            v = float(d.get("equity") or 0)
            peak = max(peak, v)
            if peak > 0:
                mdd = max(mdd, (peak - v) / peak)
        print(f"{t0} equity={e0:.2f}  ->  {t1} equity={e1:.2f}")
        print(f"change={e1 - e0:+.2f} U ({(e1 / e0 - 1) * 100 if e0 else 0:+.2f}%)   max_drawdown={mdd * 100:.1f}%")
        # daily
        by_day: dict[str, list[float]] = defaultdict(list)
        for d in eq:
            k = time.strftime("%Y-%m-%d", time.localtime(float(d.get("ts") or 0)))
            by_day[k].append(float(d.get("equity") or 0))
        days = sorted(by_day)
        print(f"\nlast 14 days (first->last equity of day):")
        pos = neg = 0
        for k in days:
            v = by_day[k]
            chg = v[-1] - v[0]
            if chg > 0:
                pos += 1
            elif chg < 0:
                neg += 1
        for k in days[-14:]:
            v = by_day[k]
            chg = v[-1] - v[0]
            print(f"   {k}  {v[0]:>9.2f} -> {v[-1]:>9.2f}   {chg:>+9.2f} U")
        print(f"\nday count: {len(days)}   up days={pos}   down days={neg}   "
              f"win-day rate={pct(pos, pos + neg):.0f}%")
    else:
        print("no equity snapshots in window")

    # ---------- exit audit ----------
    live_p = SD / "exit_audit_live.jsonl"
    ex = load_jsonl(live_p if live_p.exists() else SD / "exit_audit.jsonl", since, "exit_ts")
    ex = [d for d in ex if str(d.get("source") or "live").lower() != "replay"]
    print()
    print("=" * 74)
    print(f"EXIT AUDIT ({label})  n={len(ex)}")
    print("=" * 74)
    if not ex:
        print("no exits in window")
        return 0

    wins = [d for d in ex if d.get("is_win")]
    print(f"WIN RATE = {pct(len(wins), len(ex)):.1f}%   ({len(wins)} win / {len(ex) - len(wins)} lose)")
    rs = [float(d.get("pnl_r") or 0.0) for d in ex]
    wr_r = [r for r in rs if r > 0]
    lr = [r for r in rs if r < 0]
    gp, gl = sum(wr_r), abs(sum(lr))
    print(f"sum_R={sum(rs):+.2f}   gross_win_R={gp:.2f}  gross_loss_R={gl:.2f}   "
          f"PF(R)={gp / gl if gl else float('inf'):.2f}")
    print(f"avg_R={sum(rs) / len(rs):+.4f}   avg_win_R={gp / len(wr_r) if wr_r else 0:+.4f}   "
          f"avg_loss_R={-gl / len(lr) if lr else 0:+.4f}")

    tiny = [r for r in rs if abs(r) < 0.05]
    print(f"\n|R| < 0.05 (near-zero churn exits): {len(tiny)}  = {pct(len(tiny), len(ex)):.1f}% of all exits")
    print("   -> these pay full round-trip fees for ~no move")

    print("\npnl_class distribution:")
    for k, v in Counter(str(d.get("pnl_class") or "?") for d in ex).most_common():
        print(f"   {k:<22} {v:>7}  {pct(v, len(ex)):>5.1f}%")

    print("\nBY EXIT REASON (sorted by total R):")
    print(f"{'exit_reason':<26}{'n':>7}{'%':>6}{'win%':>7}{'sum_R':>10}{'avg_R':>9}")
    print("-" * 65)
    agg: dict[str, list[dict]] = defaultdict(list)
    for d in ex:
        agg[str(d.get("exit_reason") or "?")].append(d)
    for k, rows in sorted(agg.items(), key=lambda kv: sum(float(r.get("pnl_r") or 0) for r in kv[1])):
        n = len(rows)
        w = sum(1 for r in rows if r.get("is_win"))
        s = sum(float(r.get("pnl_r") or 0) for r in rows)
        print(f"{k[:25]:<26}{n:>7}{pct(n, len(ex)):>5.1f}%{pct(w, n):>6.0f}%{s:>+10.2f}{s / n:>+9.4f}")

    print("\nBY HOLD TIME:")
    print(f"{'bucket':<22}{'n':>7}{'%':>6}{'win%':>7}{'sum_R':>10}{'avg_R':>9}")
    print("-" * 61)
    hb: dict[str, list[dict]] = defaultdict(list)
    for d in ex:
        hb[bucket_hold(int(d.get("hold_bars") or 0))].append(d)
    order = ["0-1 bar (<=3m)", "2-5 bars (<=15m)", "6-20 bars (<=1h)", "21-100 bars (<=5h)", ">100 bars (>5h)"]
    for k in order:
        rows = hb.get(k) or []
        if not rows:
            continue
        n = len(rows)
        w = sum(1 for r in rows if r.get("is_win"))
        s = sum(float(r.get("pnl_r") or 0) for r in rows)
        print(f"{k:<22}{n:>7}{pct(n, len(ex)):>5.1f}%{pct(w, n):>6.0f}%{s:>+10.2f}{s / n:>+9.4f}")

    print("\nBY SIDE:")
    for k in ("LONG", "SHORT"):
        rows = [d for d in ex if str(d.get("side")).upper() == k]
        if rows:
            n = len(rows)
            w = sum(1 for r in rows if r.get("is_win"))
            s = sum(float(r.get("pnl_r") or 0) for r in rows)
            print(f"   {k:<6} n={n:<6} win%={pct(w, n):>5.1f}  sum_R={s:>+8.2f}  avg_R={s / n:>+.4f}")

    print("\nBY OMEGA BUCKET:")
    ob: dict[str, list[dict]] = defaultdict(list)
    for d in ex:
        ob[str(d.get("omega_bucket") or "?")].append(d)
    for k, rows in sorted(ob.items(), key=lambda kv: sum(float(r.get("pnl_r") or 0) for r in kv[1])):
        n = len(rows)
        w = sum(1 for r in rows if r.get("is_win"))
        s = sum(float(r.get("pnl_r") or 0) for r in rows)
        print(f"   {k:<24} n={n:<6} win%={pct(w, n):>5.1f}  sum_R={s:>+8.2f}  avg_R={s / n:>+.4f}")

    print("\nPER COIN (sorted by sum_R):")
    print(f"{'coin':<10}{'n':>7}{'win%':>7}{'sum_R':>10}{'avg_R':>9}")
    print("-" * 43)
    pc: dict[str, list[dict]] = defaultdict(list)
    for d in ex:
        pc[str(d.get("coin") or "?")].append(d)
    for k, rows in sorted(pc.items(), key=lambda kv: sum(float(r.get("pnl_r") or 0) for r in kv[1])):
        n = len(rows)
        w = sum(1 for r in rows if r.get("is_win"))
        s = sum(float(r.get("pnl_r") or 0) for r in rows)
        print(f"{k:<10}{n:>7}{pct(w, n):>6.0f}%{s:>+10.2f}{s / n:>+9.4f}")

    # ---------- fee drag ----------
    print()
    print("=" * 74)
    print("FEE DRAG (from audit_24h.json snapshot)")
    print("=" * 74)
    try:
        a = json.loads((SD / "audit_24h.json").read_text(encoding="utf-8"))
        loc = a.get("local") or {}
        g, fee, net = float(loc.get("pnl_sum") or 0), float(loc.get("fee_sum") or 0), float(loc.get("net") or 0)
        w, l = int(loc.get("win") or 0), int(loc.get("lose") or 0)
        print(f"window: {time.strftime('%Y-%m-%d %H:%M', time.localtime(float(a.get('window_start') or 0)))} "
              f"-> {time.strftime('%Y-%m-%d %H:%M', time.localtime(float(a.get('window_end') or 0)))}")
        print(f"closed={loc.get('closed_n')}  opens={loc.get('opens_n')}  win={w} lose={l}  "
              f"WR={pct(w, w + l):.1f}%")
        print(f"gross_pnl={g:+.2f}U   fees={fee:.2f}U   NET={net:+.2f}U")
        if g > 0:
            print(f"\n  fees are {fee / g * 100:.0f}% of gross profit  -> fee alone flips profit to loss")
        if loc.get("closed_n"):
            print(f"  avg fee per closed trade = {fee / float(loc['closed_n']):.2f} U")
    except Exception as e:
        print("audit_24h unavailable:", e)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
