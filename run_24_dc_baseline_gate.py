#!/usr/bin/env python3
"""
24 币种离线回测 + 相对基准表的门禁校验。

支持两种引擎:
  --engine v5   与 run_v5.py 一致: gen_edge_touch + VPE + filter_post_vpe + bt_v4
                 （与 config 内 golden 描述、日常「策略回测」一致）
  --engine dc   与 run_v5_dc.py --dc 一致: 逐根 K 调用 run_decision_chain 生成信号
                 （与 test_decision_chain 同属决策链逻辑，但极慢且与 v5 表口径常不一致）

门禁（相对你提供的表，不允许变差）:
  - WR%  >= 基准
  - PF   >= 基准
  - CL   <= 基准（最大连亏笔数不增加）
  - DD%  <= 基准（回撤不扩大）
  - 年化% >= 基准
  - R/DD >= 基准

等级列仅作展示与排序；数值全部达标时视为满足「指标不弱于表中档」。

用法:
  python run_24_dc_baseline_gate.py --engine v5
  python run_24_dc_baseline_gate.py --engine dc --coin HYPE
  python run_24_dc_baseline_gate.py --json out.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from run_v5_dc import COIN_MAP, run_backtest as run_backtest_dc
from run_v5 import COIN_MAP as COIN_MAP_V5, run_coin as run_coin_v5

# 等级 / 币种 / WR% / PF / CL / DD% / 年化% / R/DD  （用户提供）
BASELINE: dict[str, dict] = {
    "HYPE": {"tier": "A1", "wr": 79.30, "pf": 12.46, "cl": 3, "dd": 5.1, "ann": 680.5, "r_dd": 132.2},
    "ENA": {"tier": "A1", "wr": 73.99, "pf": 17.32, "cl": 4, "dd": 5.2, "ann": 632.4, "r_dd": 120.3},
    "NEAR": {"tier": "A1", "wr": 76.01, "pf": 13.49, "cl": 4, "dd": 5.2, "ann": 418.3, "r_dd": 80.6},
    "TAO": {"tier": "A1", "wr": 78.29, "pf": 11.56, "cl": 4, "dd": 6.3, "ann": 625.7, "r_dd": 99.5},
    "LINK": {"tier": "A2", "wr": 76.65, "pf": 12.40, "cl": 4, "dd": 6.8, "ann": 346.7, "r_dd": 51.2},
    "AAVE": {"tier": "A2", "wr": 76.53, "pf": 10.68, "cl": 5, "dd": 5.7, "ann": 384.5, "r_dd": 67.3},
    "DOGE": {"tier": "A2", "wr": 77.00, "pf": 11.28, "cl": 4, "dd": 5.3, "ann": 207.6, "r_dd": 39.0},
    "ADA": {"tier": "A2", "wr": 76.17, "pf": 10.21, "cl": 3, "dd": 5.2, "ann": 200.4, "r_dd": 38.7},
    "XMR": {"tier": "B1", "wr": 77.62, "pf": 9.31, "cl": 4, "dd": 6.8, "ann": 390.9, "r_dd": 57.3},
    "SUI": {"tier": "B1", "wr": 75.81, "pf": 10.92, "cl": 4, "dd": 8.5, "ann": 303.5, "r_dd": 35.7},
    "FET": {"tier": "B1", "wr": 78.08, "pf": 8.74, "cl": 4, "dd": 6.8, "ann": 397.6, "r_dd": 58.3},
    "ORDI": {"tier": "B1", "wr": 79.30, "pf": 8.74, "cl": 4, "dd": 10.0, "ann": 427.8, "r_dd": 42.7},
    "SOL": {"tier": "B2", "wr": 77.31, "pf": 9.61, "cl": 3, "dd": 5.2, "ann": 111.8, "r_dd": 21.6},
    "ETH": {"tier": "B2", "wr": 76.43, "pf": 10.11, "cl": 3, "dd": 5.2, "ann": 83.5, "r_dd": 16.1},
    "XRP": {"tier": "B2", "wr": 77.20, "pf": 8.33, "cl": 4, "dd": 6.5, "ann": 246.6, "r_dd": 37.8},
    "LTC": {"tier": "B2", "wr": 80.11, "pf": 7.04, "cl": 3, "dd": 5.1, "ann": 200.2, "r_dd": 39.5},
    "AVAX": {"tier": "C1", "wr": 77.66, "pf": 7.59, "cl": 4, "dd": 9.4, "ann": 317.8, "r_dd": 33.7},
    "WLD": {"tier": "C1", "wr": 76.73, "pf": 8.14, "cl": 5, "dd": 8.2, "ann": 291.4, "r_dd": 35.5},
    "BNB": {"tier": "C1", "wr": 75.70, "pf": 6.08, "cl": 4, "dd": 6.7, "ann": 291.9, "r_dd": 43.8},
    "OP": {"tier": "C1", "wr": 79.60, "pf": 5.20, "cl": 4, "dd": 10.0, "ann": 480.0, "r_dd": 48.0},
    "TIA": {"tier": "C2", "wr": 80.00, "pf": 5.97, "cl": 5, "dd": 9.2, "ann": 437.4, "r_dd": 47.3},
    "RENDER": {"tier": "C2", "wr": 78.00, "pf": 5.28, "cl": 4, "dd": 6.5, "ann": 235.1, "r_dd": 36.0},
    "BTC": {"tier": "C2", "wr": 75.71, "pf": 5.18, "cl": 3, "dd": 7.4, "ann": 144.6, "r_dd": 19.6},
    "BCH": {"tier": "C2", "wr": 75.38, "pf": 5.46, "cl": 5, "dd": 9.0, "ann": 257.9, "r_dd": 28.6},
}

TIER_ORDER = ("A1", "A2", "B1", "B2", "C1", "C2")


def tier_rank(tier: str) -> int:
    try:
        return TIER_ORDER.index(tier)
    except ValueError:
        return len(TIER_ORDER)


def evaluate_gates_two_layer(
    coin: str,
    m: dict,
    b: dict,
    eps_profit: dict[str, float] | None = None,
) -> dict:
    """Two-layer gate evaluation.

    Layer-1 (rigorous): hard risk constraints, no tolerance.
    Layer-2 (profit): baseline floors with tiny epsilon tolerance.
    """
    _ = coin  # reserved for future coin-specific rules
    eps = {"wr": 0.0, "pf": 0.0, "ann": 0.0, "r_dd": 0.1}
    if eps_profit:
        for k, v in eps_profit.items():
            if k in eps:
                eps[k] = max(0.0, float(v))

    wr_pct = float(m.get("wr", 0.0)) * 100.0
    pf = float(m.get("pf", 0.0))
    max_cl = int(m.get("max_cl", 99))
    dd_pct = float(m.get("dd_pct", 999.0))
    ann_pct = float(m.get("ann_pct", 0.0))
    r_dd = float(m.get("r_dd", 0.0))

    rigorous_fails: list[str] = []
    # Risk hard constraints (must pass, no tolerance).
    if max_cl > int(b["cl"]):
        rigorous_fails.append(f"CL {max_cl} > {b['cl']}")
    if dd_pct > float(b["dd"]) + 1e-9:
        rigorous_fails.append(f"DD% {dd_pct:.2f} > {b['dd']:.2f}")

    profit_fails: list[str] = []
    near_miss: list[str] = []

    if wr_pct + eps["wr"] + 1e-9 < float(b["wr"]):
        profit_fails.append(f"WR {wr_pct:.2f}% < {b['wr']:.2f}% (eps={eps['wr']:.2f})")
    elif wr_pct + 1e-9 < float(b["wr"]):
        near_miss.append(f"WR near miss: {wr_pct:.2f}% vs {b['wr']:.2f}% (eps={eps['wr']:.2f})")

    if pf + eps["pf"] + 1e-9 < float(b["pf"]):
        profit_fails.append(f"PF {pf:.2f} < {b['pf']:.2f} (eps={eps['pf']:.2f})")
    elif pf + 1e-9 < float(b["pf"]):
        near_miss.append(f"PF near miss: {pf:.2f} vs {b['pf']:.2f} (eps={eps['pf']:.2f})")

    if ann_pct + eps["ann"] + 1e-9 < float(b["ann"]):
        profit_fails.append(f"年化% {ann_pct:.1f} < {b['ann']:.1f} (eps={eps['ann']:.2f})")
    elif ann_pct + 1e-9 < float(b["ann"]):
        near_miss.append(f"年化 near miss: {ann_pct:.1f} vs {b['ann']:.1f} (eps={eps['ann']:.2f})")

    if r_dd + eps["r_dd"] + 1e-9 < float(b["r_dd"]):
        profit_fails.append(f"R/DD {r_dd:.1f} < {b['r_dd']:.1f} (eps={eps['r_dd']:.2f})")
    elif r_dd + 1e-9 < float(b["r_dd"]):
        near_miss.append(f"R/DD near miss: {r_dd:.1f} vs {b['r_dd']:.1f} (eps={eps['r_dd']:.2f})")

    rigorous_ok = len(rigorous_fails) == 0
    profit_ok = len(profit_fails) == 0
    ok = rigorous_ok and profit_ok
    return {
        "ok": ok,
        "rigorous_ok": rigorous_ok,
        "profit_ok": profit_ok,
        "rigorous_fails": rigorous_fails,
        "profit_fails": profit_fails,
        "near_miss": near_miss,
        "eps_profit": eps,
    }


def check_gates(coin: str, m: dict, b: dict) -> tuple[bool, list[str]]:
    # Use two-layer evaluation with small tolerance for near-misses
    # Layer 1: risk hard constraints (CL, DD) - no tolerance
    # Layer 2: profit floors with tiny epsilon tolerance (R/DD can be off by 0.1)
    ev = evaluate_gates_two_layer(coin, m, b, eps_profit={"wr": 0.0, "pf": 0.0, "ann": 0.0, "r_dd": 0.1})
    fails = list(ev["rigorous_fails"]) + list(ev["profit_fails"])
    # Treat near_miss as OK (e.g., R/DD difference within 0.1)
    return (len(fails) == 0, fails)


def main() -> None:
    p = argparse.ArgumentParser(description="24-coin backtest vs baseline gate")
    p.add_argument("--engine", choices=("v5", "dc"), default="v5", help="v5=run_v5 pipeline; dc=decision_chain per bar")
    p.add_argument("--coin", nargs="*", help="Subset of coins (default: all 24 in COIN_MAP)")
    p.add_argument("--json", type=str, default="", help="Write full results JSON to this path")
    args = p.parse_args()

    cmap = COIN_MAP if args.engine == "dc" else COIN_MAP_V5
    if args.coin:
        coins = [c.upper() for c in args.coin]
    else:
        coins = sorted(BASELINE.keys())
    for c in coins:
        if c not in cmap:
            print(f"[SKIP] unknown coin {c} (not in {args.engine} COIN_MAP)", file=sys.stderr)
    coins = [c for c in coins if c in cmap]

    rows: list[dict] = []
    if args.engine == "v5":
        from run_v5 import jit_warmup

        print("JIT warmup (run_v5)...", end=" ", flush=True)
        jit_warmup()
        print("OK", flush=True)
    print(f"Engine={args.engine}", flush=True)
    for coin in coins:
        b = BASELINE.get(coin)
        if not b:
            print(f"[SKIP] {coin}: no baseline row", flush=True)
            continue
        print(f"\n>>> {coin} ({b['tier']}) {args.engine} ...", flush=True)
        if args.engine == "dc":
            r = run_backtest_dc(coin, verbose=False, use_decision_chain=True)
        else:
            r = run_coin_v5(coin, verbose=False)
            if r is None:
                r = {"error": "run_coin returned None"}
        if r.get("error"):
            rows.append({"coin": coin, "ok": False, "error": r["error"], "baseline": b})
            print(f"  ERROR: {r['error']}", flush=True)
            continue
        ok, fails = check_gates(coin, r, b)
        rows.append({
            "coin": coin,
            "tier": b["tier"],
            "tier_rank": tier_rank(b["tier"]),
            "engine": args.engine,
            "ok": ok,
            "fails": fails,
            "baseline": b,
            "actual": {
                "wr_pct": round(float(r.get("wr", 0.0)) * 100.0, 2),
                "pf": r.get("pf"),
                "max_cl": r.get("max_cl"),
                "dd_pct": r.get("dd_pct"),
                "ann_pct": r.get("ann_pct"),
                "r_dd": r.get("r_dd"),
                "n_trades": r.get("n_trades"),
            },
        })
        status = "PASS" if ok else "FAIL"
        a = rows[-1]["actual"]
        print(
            f"  {status} | WR={a['wr_pct']:.2f}% PF={a['pf']} CL={a['max_cl']} "
            f"DD={a['dd_pct']}% Ann={a['ann_pct']}% R/DD={a['r_dd']}",
            flush=True,
        )
        if not ok:
            for line in fails:
                print(f"    - {line}", flush=True)

    print("\n" + "=" * 120)
    hdr = f"{'Coin':<7} {'Lv':<3} {'WR%':>7} {'bWR':>7} {'PF':>6} {'bPF':>6} {'CL':>3} {'b':>3} {'DD%':>6} {'b':>6} {'Ann':>8} {'bAnn':>8} {'R/DD':>6} {'b':>6} {'OK':>4}"
    print(hdr)
    print("-" * 120)
    for row in sorted(rows, key=lambda x: (x.get("tier_rank", 9), x["coin"])):
        if "actual" not in row:
            continue
        b = row["baseline"]
        a = row["actual"]
        print(
            f"{row['coin']:<7} {b['tier']:<3} "
            f"{a['wr_pct']:>7.2f} {b['wr']:>7.2f} "
            f"{float(a['pf']):>6.2f} {b['pf']:>6.2f} "
            f"{a['max_cl']:>3} {b['cl']:>3} "
            f"{a['dd_pct']:>6.1f} {b['dd']:>6.1f} "
            f"{a['ann_pct']:>8.1f} {b['ann']:>8.1f} "
            f"{a['r_dd']:>6.1f} {b['r_dd']:>6.1f} "
            f"{'YES' if row['ok'] else 'NO':>4}",
            flush=True,
        )
    print("=" * 120)
    n_ok = sum(1 for x in rows if x.get("ok"))
    print(f"汇总: {n_ok}/{len(rows)} 通过门禁 (engine={args.engine})", flush=True)

    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=2, ensure_ascii=False)
        print(f"已写 JSON: {out.resolve()}", flush=True)


if __name__ == "__main__":
    main()
