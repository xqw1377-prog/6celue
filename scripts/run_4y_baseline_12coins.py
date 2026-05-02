"""
4 年 per-coin baseline — A1 / A2 / B1 共 12 币

直接调 run_v5.run_coin（产生用户目标表的同款引擎），逐币跑全 4 年 parquet，
比对预期 WR / PF / CL / DD / Ann / R-over-DD。

用法：
    python scripts/run_4y_baseline_12coins.py
    python scripts/run_4y_baseline_12coins.py --tier A1   # 只跑某一档
    python scripts/run_4y_baseline_12coins.py --strict    # 偏离>容忍度则 exit 1

输出：
    outputs/4y_baseline_per_coin/baseline_<TS>.json
    outputs/4y_baseline_per_coin/latest.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import run_v5  # noqa: E402

# (tier, coin) -> (WR%, PF, max_CL, DD%, Ann%, R/DD)  — 24 币完整目标表
EXPECTED: dict[str, dict[str, tuple[float, float, int, float, float, float]]] = {
    "A1": {
        "HYPE": (79.30, 12.46, 3, 5.1, 680.5, 132.2),
        "ENA":  (73.99, 17.32, 4, 5.2, 632.4, 120.3),
        "NEAR": (76.01, 13.49, 4, 5.2, 418.3, 80.6),
        "TAO":  (78.29, 11.56, 4, 6.3, 625.7, 99.5),
    },
    "A2": {
        "LINK": (76.65, 12.40, 4, 6.8, 346.7, 51.2),
        "AAVE": (76.53, 10.68, 5, 5.7, 384.5, 67.3),
        "DOGE": (77.00, 11.28, 4, 5.3, 207.6, 39.0),
        "ADA":  (76.17, 10.21, 3, 5.2, 200.4, 38.7),
    },
    "B1": {
        "XMR":  (77.62, 9.31, 4, 6.8, 390.9, 57.3),
        "SUI":  (75.81, 10.92, 4, 8.5, 303.5, 35.7),
        "FET":  (78.08, 8.74, 4, 6.8, 397.6, 58.3),
        "ORDI": (79.30, 8.74, 4, 10.0, 427.8, 42.7),
    },
    "B2": {
        "SOL":  (77.31, 9.61, 3, 5.2, 111.8, 21.6),
        "ETH":  (76.43, 10.11, 3, 5.2, 83.5, 16.1),
        "XRP":  (77.20, 8.33, 4, 6.5, 246.6, 37.8),
        "LTC":  (80.11, 7.04, 3, 5.1, 200.2, 39.5),
    },
    "C1": {
        "AVAX": (77.66, 7.59, 4, 9.4, 317.8, 33.7),
        "WLD":  (76.73, 8.14, 5, 8.2, 291.4, 35.5),
        "BNB":  (75.70, 6.08, 4, 6.7, 291.9, 43.8),
        "OP":   (79.60, 5.20, 4, 10.0, 480.0, 48.0),
    },
    "C2": {
        "TIA":    (80.00, 5.97, 5, 9.2, 437.4, 47.3),
        "RENDER": (78.00, 5.28, 4, 6.5, 235.1, 36.0),
        "BTC":    (75.71, 5.18, 3, 7.4, 144.6, 19.6),
        "BCH":    (75.38, 5.46, 5, 9.0, 257.9, 28.6),
    },
}

# 容忍度（绝对值）
TOLERANCE = {
    "wr_pct":     1.0,    # ±1%
    "pf":         0.5,    # ±0.5
    "max_cl":     1,      # ±1
    "dd_pct":     1.5,    # ±1.5%
    "ann_pct":    50.0,   # ±50% (年化波动可较大)
    "r_dd":       8.0,    # ±8
}


def _within_tol(actual: float, expected: float, tol: float) -> bool:
    if actual is None or expected is None:
        return False
    return abs(float(actual) - float(expected)) <= float(tol)


def _check_metrics(actual: dict, expected_tuple: tuple) -> dict:
    """Compare actual metrics dict to expected tuple. Return per-metric pass + diff."""
    exp = {
        "wr_pct":  expected_tuple[0],
        "pf":      expected_tuple[1],
        "max_cl":  expected_tuple[2],
        "dd_pct":  expected_tuple[3],
        "ann_pct": expected_tuple[4],
        "r_dd":    expected_tuple[5],
    }
    act = {
        "wr_pct":  float(actual.get("wr", 0.0)) * 100.0,
        "pf":      float(actual.get("pf", 0.0)),
        "max_cl":  int(actual.get("max_cl", 0)),
        "dd_pct":  float(actual.get("dd_pct", 0.0)),
        "ann_pct": float(actual.get("ann_pct", 0.0)),
        "r_dd":    float(actual.get("r_dd", 0.0)),
    }
    checks = {}
    all_pass = True
    for k in exp:
        ok = _within_tol(act[k], exp[k], TOLERANCE[k])
        checks[k] = {
            "actual":   round(act[k], 2),
            "expected": exp[k],
            "diff":     round(act[k] - exp[k], 2),
            "tol":      TOLERANCE[k],
            "passed":   bool(ok),
        }
        if not ok:
            all_pass = False
    return {"all_passed": all_pass, "checks": checks, "actual": act, "expected": exp}


def main() -> int:
    ap = argparse.ArgumentParser(description="Run 4y baseline for expected coins by tier")
    ap.add_argument("--tier", choices=sorted(EXPECTED.keys()) + ["ALL"], default="ALL")
    ap.add_argument("--strict", action="store_true",
                    help="Exit 1 if any coin metric outside tolerance")
    ap.add_argument("--out-dir", default="outputs/4y_baseline_per_coin")
    args = ap.parse_args()

    tiers = list(EXPECTED.keys()) if args.tier == "ALL" else [args.tier]

    out_dir = ROOT / args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_path = out_dir / f"baseline_{stamp}.json"

    results: list[dict] = []
    t_start = time.time()

    for tier in tiers:
        for coin in EXPECTED[tier]:
            t0 = time.time()
            print(f"\n[{tier}] {coin:<5}  ... ", end="", flush=True)
            try:
                m = run_v5.run_coin(coin, verbose=False)
            except Exception as e:
                print(f"ERROR: {type(e).__name__}: {e}", flush=True)
                results.append({
                    "tier": tier, "coin": coin,
                    "error": f"{type(e).__name__}: {e}",
                    "seconds": round(time.time() - t0, 1),
                })
                continue
            cmp = _check_metrics(m, EXPECTED[tier][coin])
            row = {
                "tier": tier,
                "coin": coin,
                "n_trades": int(m.get("n_trades", 0)),
                "metrics_actual": cmp["actual"],
                "metrics_expected": cmp["expected"],
                "checks": cmp["checks"],
                "all_passed": cmp["all_passed"],
                "seconds": round(time.time() - t0, 1),
            }
            results.append(row)
            status = "PASS" if cmp["all_passed"] else "FAIL"
            a = cmp["actual"]
            print(
                f"trades={row['n_trades']:>4}  "
                f"WR={a['wr_pct']:>5.2f}%  PF={a['pf']:>5.2f}  CL={a['max_cl']:>2}  "
                f"DD={a['dd_pct']:>4.1f}%  Ann={a['ann_pct']:>6.1f}%  R/DD={a['r_dd']:>5.1f}  "
                f"[{status}] {row['seconds']:.1f}s",
                flush=True,
            )

    total_seconds = round(time.time() - t_start, 1)
    n_pass = sum(1 for r in results if r.get("all_passed"))
    n_fail = sum(1 for r in results if not r.get("all_passed") and "error" not in r)
    n_err = sum(1 for r in results if "error" in r)

    summary = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "engine": "run_v5.run_coin (V4LiveTrader, single-coin, no portfolio gates)",
        "tolerances": TOLERANCE,
        "total_seconds": total_seconds,
        "tier_filter": args.tier,
        "n_coins_total": len(results),
        "n_coins_pass": n_pass,
        "n_coins_fail": n_fail,
        "n_coins_error": n_err,
        "all_passed": (n_fail == 0 and n_err == 0),
        "results": results,
    }
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "latest.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # ---- Comparison table ----
    print("\n" + "=" * 120)
    print(f"{'tier':<5} {'coin':<6} {'trades':>7}   "
          f"{'WR%':>7} {'PF':>7} {'CL':>4} {'DD%':>6} {'Ann%':>8} {'R/DD':>7}   "
          f"vs   {'WR%':>7} {'PF':>7} {'CL':>4} {'DD%':>6} {'Ann%':>8} {'R/DD':>7}   status")
    for r in results:
        if "error" in r:
            print(f"{r['tier']:<5} {r['coin']:<6} ERROR: {r['error']}")
            continue
        a = r["metrics_actual"]; e = r["metrics_expected"]
        st = "PASS" if r["all_passed"] else "FAIL"
        print(
            f"{r['tier']:<5} {r['coin']:<6} {r['n_trades']:>7}   "
            f"{a['wr_pct']:>6.2f}% {a['pf']:>6.2f} {a['max_cl']:>4} {a['dd_pct']:>5.1f}% {a['ann_pct']:>7.1f}% {a['r_dd']:>6.1f}     "
            f"{e['wr_pct']:>6.2f}% {e['pf']:>6.2f} {e['max_cl']:>4} {e['dd_pct']:>5.1f}% {e['ann_pct']:>7.1f}% {e['r_dd']:>6.1f}   {st}"
        )
    print(f"\nTotal: {n_pass} pass, {n_fail} fail, {n_err} error  (run time: {total_seconds:.1f}s)")
    print(f"Report: {out_path}")

    if args.strict and not summary["all_passed"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
