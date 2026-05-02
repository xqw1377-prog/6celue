"""For recent live losses, compute (exit_price - entry_price) / entry_price ratio.

If the median loss is close to 1.2% (for leverage=50), the ZERO_LIQUIDATION
exchange-side stop is the dominant exit mechanism.
"""
import json, time
from collections import Counter
from pathlib import Path

data = json.loads(Path("state_live/state.json").read_text(encoding="utf-8"))
now = time.time()
t_from = now - 48 * 3600

trades = [
    t for t in data.get("trades", []) or []
    if float(t.get("closed_at") or 0) >= t_from
    and float(t.get("entry_price") or 0) > 0
    and float(t.get("exit_price") or 0) > 0
]
print(f"recent (48h) closed trades with prices: {len(trades)}")

buckets_all = {"<0.8%": 0, "0.8-1.0%": 0, "1.0-1.15%": 0, "1.15-1.35%": 0, "1.35-2.0%": 0, ">2%": 0}
buckets_losses = dict(buckets_all)
outcomes = Counter()
reason_counter = Counter()
dists = []
loss_dists = []
for t in trades:
    ep = float(t["entry_price"])
    xp = float(t["exit_price"])
    side = str(t.get("side", "")).upper()
    signal_type = str(t.get("signal_type", ""))
    pnl = float(t.get("pnl_usd") or 0)
    outcome = str(t.get("outcome") or "")
    reason = str(t.get("exit_reason_cn") or t.get("exit_reason") or "")[:40]
    pct = abs(xp - ep) / ep * 100.0
    # signed pct: adverse (negative) if position lost
    is_adverse = (side in {"LONG", "BUY"} and xp < ep) or (side in {"SHORT", "SELL"} and xp > ep)
    dists.append(pct)
    if is_adverse:
        loss_dists.append(pct)
    outcomes[outcome] += 1
    reason_counter[reason] += 1

    def _bucket(x: float) -> str:
        if x < 0.8: return "<0.8%"
        if x < 1.0: return "0.8-1.0%"
        if x < 1.15: return "1.0-1.15%"
        if x < 1.35: return "1.15-1.35%"
        if x < 2.0: return "1.35-2.0%"
        return ">2%"

    b = _bucket(pct)
    buckets_all[b] += 1
    if is_adverse:
        buckets_losses[b] += 1

print("\noutcomes:", dict(outcomes))
print("top exit reasons:")
for r, n in reason_counter.most_common(10):
    print(f"  {n:>4}  {r}")

print("\n|price move| %% distribution (all trades):")
for b, n in buckets_all.items():
    print(f"  {b:<10} {n}")

print("\n|price move| %% distribution (ADVERSE / losing side only):")
for b, n in buckets_losses.items():
    print(f"  {b:<10} {n}")

if dists:
    dists.sort()
    loss_dists.sort()
    def pct_at(xs, q):
        if not xs: return 0.0
        return xs[int(len(xs) * q)]
    print(
        f"\nadverse moves: n={len(loss_dists)}  "
        f"p25={pct_at(loss_dists, 0.25):.3f}%  "
        f"p50={pct_at(loss_dists, 0.50):.3f}%  "
        f"p75={pct_at(loss_dists, 0.75):.3f}%  "
        f"p90={pct_at(loss_dists, 0.90):.3f}%"
    )
    print(
        f"all moves:     n={len(dists)}       "
        f"p25={pct_at(dists, 0.25):.3f}%  "
        f"p50={pct_at(dists, 0.50):.3f}%  "
        f"p75={pct_at(dists, 0.75):.3f}%  "
        f"p90={pct_at(dists, 0.90):.3f}%"
    )
