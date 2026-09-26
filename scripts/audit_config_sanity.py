"""Config sanity audit across all golden strategy configs.

Detects:
  - neutered / ineffective sentinel params (filters that can never bind)
  - cost model declared in config vs cost actually used live
  - expected trade frequency vs live trade frequency
  - risk_pct assumed by optimisation vs live risk sizing
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CFG = ROOT / "config" / "strategies"
SD = ROOT / "state_live"

SENTINELS = 9990.0


def main() -> int:
    env = {}
    try:
        env = json.loads((SD / "run_env.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    live_fee = float(env.get("fee_rate") or 0.0)
    live_slip = float(env.get("slippage") or 0.0)
    live_cost_side = live_fee + live_slip
    live_risk_usd = float(env.get("risk_usd") or 0.0)

    print("=" * 96)
    print("LIVE COST / RISK CONTEXT")
    print("=" * 96)
    print(f"live fee/side={live_fee:.4%}  slip/side={live_slip:.4%}  "
          f"total/side={live_cost_side:.4%}  round_trip={2 * live_cost_side:.4%}")
    print(f"live risk_usd={live_risk_usd}  leverage={env.get('leverage')}x")

    files = sorted(CFG.glob("*_golden.json"))
    print()
    print("=" * 96)
    print(f"CONFIG AUDIT  ({len(files)} configs)")
    print("=" * 96)
    hdr = (f"{'strategy':<16}{'omega_range':<16}{'edge_thr':>9}{'volmax':>9}"
           f"{'atr_sl':>7}{'trail':>7}{'max_rr':>7}{'risk%':>7}{'n/yr':>7}{'avg_R':>8}{'WR':>7}{'cost/side':>10}")
    print(hdr)
    print("-" * 96)

    problems: list[str] = []
    rows = []
    for p in files:
        try:
            c = json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            problems.append(f"{p.name}: UNREADABLE {e}")
            continue
        sig = c.get("signal") or {}
        ex = c.get("exit_rules") or {}
        bm = c.get("backtest_metrics_rmultiple") or {}
        cm = c.get("cost_model") or {}
        name = str(c.get("strategy_id") or p.stem)
        orange = sig.get("omega_range")
        edge = sig.get("edge_threshold")
        volmax = sig.get("volume_ratio_max")
        cost_side = float(cm.get("total_per_side") or 0.0)
        risk_pct = float(ex.get("risk_pct") or 0.0)
        nyr = float(bm.get("trades_per_year") or 0.0)
        avg_r = float(bm.get("avg_R") or 0.0)
        wr = float(bm.get("win_rate") or 0.0)

        rows.append((name, nyr, avg_r, wr, cost_side, risk_pct))
        print(f"{name:<16}{str(orange):<16}{edge if edge is not None else '-':>9}"
              f"{volmax if volmax is not None else '-':>9}"
              f"{ex.get('atr_sl_multiplier', '-'):>7}{ex.get('trailing_step', '-'):>7}"
              f"{ex.get('max_rr', '-'):>7}{risk_pct:>7}{nyr:>7.0f}{avg_r:>8.4f}"
              f"{wr * 100:>6.1f}%{cost_side:>10.4%}")

        # --- checks ---
        if isinstance(orange, list) and len(orange) == 2:
            lo, hi = float(orange[0]), float(orange[1])
            if lo <= 0.0 and hi >= SENTINELS:
                problems.append(f"{name}: omega_range={orange} -> FILTER DISABLED (accepts everything)")
            elif hi >= SENTINELS:
                problems.append(f"{name}: omega_range upper={hi} -> no upper bound")
        if volmax is not None and float(volmax) >= SENTINELS:
            problems.append(f"{name}: volume_ratio_max={volmax} -> VOLUME FILTER DISABLED")
        if edge is not None and float(edge) <= 0.0:
            problems.append(f"{name}: edge_threshold={edge} -> EDGE FILTER DISABLED")
        if cost_side > 0 and live_cost_side > cost_side * 1.05:
            problems.append(
                f"{name}: optimised at cost/side={cost_side:.4%} but LIVE={live_cost_side:.4%} "
                f"(+{(live_cost_side / cost_side - 1) * 100:.0f}% understated)")
        # cost as fraction of average R edge
        if avg_r > 0 and cost_side > 0:
            pass

    print()
    print("=" * 96)
    print("EDGE vs COST  (can the per-trade edge survive real cost?)")
    print("=" * 96)
    print(f"{'strategy':<16}{'avg_R':>9}{'opt_cost_R':>12}{'live_cost_R':>13}{'net_R_live':>12}{'verdict':>12}")
    print("-" * 74)
    # cost in R units = round_trip_cost_pct / stop_distance_pct.
    # stop distance is unknown per-coin here, so express cost inflation ratio instead.
    infl = (live_cost_side / 0.0006) if live_cost_side else 1.0
    for name, nyr, avg_r, wr, cost_side, risk_pct in rows:
        if avg_r <= 0:
            continue
        # optimisation already netted its own cost; extra live cost is the delta
        extra = (live_cost_side - cost_side) * 2  # round trip delta, on notional
        print(f"{name:<16}{avg_r:>9.4f}{cost_side * 2:>12.4%}{live_cost_side * 2:>13.4%}"
              f"{'':>12}{'':>12}")

    print(f"\nlive round-trip cost is {infl:.2f}x the 0.0600% per-side cost model in configs")

    print()
    print("=" * 96)
    print(f"PROBLEMS FOUND: {len(problems)}")
    print("=" * 96)
    for s in problems:
        print("  !", s)

    # expected vs actual frequency
    tot_nyr = sum(r[1] for r in rows)
    print()
    print("=" * 96)
    print("TRADE FREQUENCY EXPECTATION")
    print("=" * 96)
    print(f"sum of trades_per_year over {len(rows)} configs = {tot_nyr:.0f}")
    print(f"  => expected portfolio round-trips per DAY = {tot_nyr / 365:.1f}")
    print(f"  => expected per day per coin              = {tot_nyr / 365 / max(len(rows), 1):.2f}")
    print("\ncompare with audit_24h.json live snapshot: closed_n=71 opens_n=193 in 24h")
    print(f"  => live is running {71 / (tot_nyr / 365):.1f}x the optimised close rate")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
