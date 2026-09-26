"""T0-T4 counterfactual timeline for one session, from production log evidence.

Read-only. T0/T1 use values the live P0 guard already computed, so no replay
and no lookahead is involved. T3 is the moment the existing trend engine was
actually permitted in production.
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parents[2]

RE_DR = re.compile(r"direction_ratio=([\d.]+)")
RE_MED = re.compile(r"median_return=([-\d.]+)")
RE_MD = re.compile(r"market_direction=(\w+)")
RE_PREG = re.compile(r"portfolio_regime[=:\s\"']+(\w+)")
RE_PENG = re.compile(r"portfolio_engine[=:\s\"']+(\w+)")

# T0/T1 are the rule under evaluation, stated explicitly, not tuned here.
BREADTH_MIN = 0.70
MEDIAN_MIN = 0.03
PERSIST_MIN = 10  # consecutive qualifying observations


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", default="2026-09-18")
    ap.add_argument("--log", default=str(ROOT / "logs" / "trading_system.log"))
    args = ap.parse_args()

    breadth: list[tuple[str, float, float, str]] = []
    pf_states: list[tuple[str, str, str]] = []
    trend_msgs: collections.Counter = collections.Counter()
    trend_first: dict[str, str] = {}
    block_reasons: collections.Counter = collections.Counter()
    seen_min: set[str] = set()
    seen_pf: set[tuple[str, str]] = set()

    with open(args.log, encoding="utf-8", errors="replace") as f:
        for line in f:
            if not line.startswith(args.day):
                continue
            ts = line[11:19]
            if "direction_ratio=" in line:
                dr, med, md = RE_DR.search(line), RE_MED.search(line), RE_MD.search(line)
                if dr and med and ts[:5] not in seen_min:
                    seen_min.add(ts[:5])
                    breadth.append((ts, float(dr.group(1)), float(med.group(1)),
                                    md.group(1) if md else "?"))
            if "portfolio_regime" in line or "portfolio_engine" in line:
                pm, pe = RE_PREG.search(line), RE_PENG.search(line)
                key = (pm.group(1) if pm else "?", pe.group(1) if pe else "?")
                if key != ("?", "?") and key not in seen_pf:
                    seen_pf.add(key)
                    pf_states.append((ts, key[0], key[1]))
            if "Trend continuation" in line:
                tail = line.split("Trend continuation", 1)[1].strip()[:60]
                trend_msgs[tail] += 1
                trend_first.setdefault(tail, ts)
            if "BLOCKED" in line:
                r = re.search(r"BLOCKED[^:]*:\s*(.{0,60})", line)
                if r:
                    block_reasons[r.group(1).strip()] += 1

    breadth.sort()
    t0 = next((b for b in breadth if b[1] >= BREADTH_MIN and b[2] >= MEDIAN_MIN), None)
    run = 0
    t1 = None
    for b in breadth:
        run = run + 1 if (b[1] >= BREADTH_MIN and b[2] >= MEDIAN_MIN) else 0
        if run >= PERSIST_MIN and t1 is None:
            t1 = b
    first_up = next((b for b in breadth if b[3] == "UP"), None)

    out = {
        "day": args.day,
        "rule_under_evaluation": {"breadth_min": BREADTH_MIN, "median_min": MEDIAN_MIN,
                                  "persist_obs": PERSIST_MIN,
                                  "note": "stated for this diagnostic; not applied to production"},
        "observations": len(breadth),
        "first_observation": breadth[0] if breadth else None,
        "T0_breadth": {
            "status": "LEFT_CENSORED",
            "first_log_observation": t0,
            "note": "crypto has no session open; true trend start may precede log window",
        },
        "T1_persistence_first_met": t1,
        "T_market_direction_first_UP": first_up,
        "portfolio_states_seen": pf_states,
        "T3_production": {
            "T3_portfolio_permission": "NEVER" if not any(e == "TREND" for _, _, e in pf_states) else "SEE_LOG",
            "T3_trend_fsm_started": "NEVER" if not trend_msgs else "SEE_LOG",
            "T3_executable_candidate": "NEVER",
            "note": "classifier-only times belong in counterfactual replay, not here",
        },
        "trend_continuation_messages": trend_msgs.most_common(15),
        "trend_continuation_first_seen": trend_first,
        "top_block_reasons": block_reasons.most_common(12),
    }

    print(f"observations={len(breadth)} first={breadth[0] if breadth else None}")
    print(f"T0 breadth LEFT_CENSORED first_log<= {BREADTH_MIN}/{MEDIAN_MIN}: {t0}")
    print(f"T1 persistence ({PERSIST_MIN} obs):               {t1}")
    print(f"T_market_direction first UP:                      {first_up}")
    print(f"T3 production portfolio=TREND:                    {out['T3_production']['T3_portfolio_permission']}")
    print(f"T3 production trend_fsm_started:                  {out['T3_production']['T3_trend_fsm_started']}")
    print("\nportfolio states seen (first occurrence):")
    for ts, reg, eng in pf_states[:15]:
        print(f"  {ts}  regime={reg:<10} engine={eng}")
    print("\ntrend continuation messages:")
    for k, v in trend_msgs.most_common(10):
        print(f"  {v:6d}  first={trend_first.get(k,'?')}  {k}")
    print("\ntop block reasons:")
    for k, v in block_reasons.most_common(10):
        print(f"  {v:6d}  {k}")

    p = ROOT / "analysis" / "trend_entry_validity_tev1_20260918" / f"live_timeline_{args.day}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {p}")


if __name__ == "__main__":
    main()
