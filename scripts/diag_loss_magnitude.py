"""Cross-check actual loss magnitude via pnl_usd / (entry_price * qty).

If the average loss-per-position-notional is close to 80% / leverage for many
trades, the ZERO_LIQUIDATION exchange stop is the dominant exit mechanism.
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
    and float(t.get("quantity") or 0) > 0
]

by_reason: dict[str, list[float]] = {}
for t in trades:
    reason = str(t.get("exit_reason_cn") or "").strip() or "(empty)"
    pnl = float(t.get("pnl_usd") or 0)
    ep = float(t.get("entry_price"))
    qty = float(t.get("quantity"))
    notional = ep * qty
    if notional <= 0:
        continue
    # loss as % of notional (positive = loss)
    pct_of_notional = -pnl / notional * 100.0  # flip sign so loss is positive
    by_reason.setdefault(reason, []).append(pct_of_notional)

print("Exit reason -> adverse price-move% of notional (positive = loss) distribution")
print(f"{'reason':<24} {'n':>4} {'p25':>8} {'p50':>8} {'p75':>8} {'p90':>8} {'max':>8}")
print("-" * 76)
for reason, vals in sorted(by_reason.items(), key=lambda x: -len(x[1])):
    vs = sorted(vals)
    def q(xs, p):
        if not xs: return 0.0
        return xs[min(int(len(xs) * p), len(xs) - 1)]
    print(f"{reason:<24} {len(vs):>4} {q(vs,0.25):>7.3f}% {q(vs,0.50):>7.3f}% "
          f"{q(vs,0.75):>7.3f}% {q(vs,0.90):>7.3f}% {max(vs):>7.3f}%")

# Global loss summary
total_pnl = sum(float(t.get("pnl_usd") or 0) for t in trades)
losses = [float(t.get("pnl_usd") or 0) for t in trades if float(t.get("pnl_usd") or 0) < 0]
wins = [float(t.get("pnl_usd") or 0) for t in trades if float(t.get("pnl_usd") or 0) > 0]
print(f"\ntotal trades: {len(trades)}  total_pnl: {total_pnl:.2f}  "
      f"wins: {len(wins)} (sum {sum(wins):.2f})  losses: {len(losses)} (sum {sum(losses):.2f})")

# For 50x leverage: margin loss of 60% means price move of 60% / 50 = 1.2% of entry.
# So notional loss % = 1.2% (of notional) when ZERO_LIQUIDATION exchange stop fires.
print("\nExpected price-move% at ZERO_LIQUIDATION fire on 50x leverage:")
print("  max_loss_pct = 50 * 0.012 = 0.60 (60% of margin)")
print("  margin_loss_distance / entry_price = 0.60 / 50 = 0.012 = 1.2% of entry")
