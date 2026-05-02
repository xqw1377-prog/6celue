"""
对硬骨头币（默认 LINK / ORDI）做快速随机采样，统计门禁各维度的失败频率与极值，
用于判断「该往哪边拧参数」而不是盲目扩大搜索。

用法:
  python scripts/diag_gate_direction_hardbone.py --trials 120 --seed 42
"""

from __future__ import annotations

import argparse
import collections
import importlib.util
import json
import random
import sys
import time
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5
from run_24_dc_baseline_gate import BASELINE, check_gates

_spec = importlib.util.spec_from_file_location(
    "hardbone_link_ordi_search", ROOT / "scripts" / "hardbone_link_ordi_search.py"
)
_hardbone = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(_hardbone)
mutate_cfg = _hardbone.mutate_cfg

DIM_KEYS = ("WR", "PF", "CL", "DD", "ANN", "RDD")


def _fail_key(line: str) -> str:
    s = str(line).strip()
    if s.startswith("WR "):
        return "WR"
    if s.startswith("PF "):
        return "PF"
    if s.startswith("CL "):
        return "CL"
    if s.startswith("DD%"):
        return "DD"
    if s.startswith("年化%"):
        return "ANN"
    if s.startswith("R/DD"):
        return "RDD"
    return "OTHER"


def _margins(coin: str, m: dict) -> dict[str, float]:
    b = BASELINE[coin]
    wr_pct = float(m.get("wr", 0.0)) * 100.0
    return {
        "WR": wr_pct - float(b["wr"]),
        "PF": float(m.get("pf", 0.0)) - float(b["pf"]),
        "CL": float(int(b["cl"])) - float(int(m.get("max_cl", 99))),
        "DD": float(b["dd"]) - float(m.get("dd_pct", 999.0)),
        "ANN": float(m.get("ann_pct", 0.0)) - float(b["ann"]),
        "RDD": float(m.get("r_dd", 0.0)) - float(b["r_dd"]),
    }


def diag_coin(coin: str, trials: int, seed: int) -> dict:
    rng = random.Random(seed)
    b = BASELINE[coin]
    path = ROOT / "data" / run_v5.COIN_MAP[coin][1]
    df = pl.read_parquet(path)
    ind = run_v5.precompute(df)
    pre = (df, ind)

    base_cfg = run_v5.load_config(coin)
    base_m = run_v5.run_coin(coin, verbose=False, cfg=base_cfg, precomputed=pre) or {}
    base_ok, base_fails = check_gates(coin, base_m, b)

    dim_fail = collections.Counter()
    pair_fail = collections.Counter()
    n_ok = 0
    best_min_margin = -1e18
    best_min_sample: dict | None = None
    # 各维度在随机样本中的最优 raw margin（单点极大，看天花板）
    best_margins = {k: -1e18 for k in DIM_KEYS}
    worst_margins = {k: 1e18 for k in DIM_KEYS}

    t0 = time.time()
    for i in range(trials):
        cfg = mutate_cfg(base_cfg, rng)
        m = run_v5.run_coin(coin, verbose=False, cfg=cfg, precomputed=pre) or {}
        ok, fails = check_gates(coin, m, b)
        mg = _margins(coin, m)
        for k in DIM_KEYS:
            best_margins[k] = max(best_margins[k], mg[k])
            worst_margins[k] = min(worst_margins[k], mg[k])

        if ok:
            n_ok += 1
        else:
            keys = sorted({_fail_key(f) for f in fails if _fail_key(f) != "OTHER"})
            for k in keys:
                dim_fail[k] += 1
            if len(keys) >= 2:
                pair_fail[tuple(keys[:2])] += 1

        mn = min(mg.values())
        if mn > best_min_margin:
            best_min_margin = mn
            best_min_sample = {
                "margins": {k: round(mg[k], 4) for k in DIM_KEYS},
                "metrics": {
                    "wr_pct": round(float(m.get("wr", 0.0)) * 100.0, 2),
                    "pf": round(float(m.get("pf", 0.0)), 4),
                    "max_cl": int(m.get("max_cl", 0) or 0),
                    "dd_pct": round(float(m.get("dd_pct", 0.0)), 4),
                    "ann_pct": round(float(m.get("ann_pct", 0.0)), 4),
                    "r_dd": round(float(m.get("r_dd", 0.0)), 4),
                },
                "iter": i,
            }

    elapsed = round(time.time() - t0, 2)
    total_fails = trials - n_ok
    if total_fails <= 0:
        dim_rate = {k: 0.0 for k in DIM_KEYS}
    else:
        dim_rate = {k: round(dim_fail.get(k, 0) / total_fails, 4) for k in DIM_KEYS}

    return {
        "coin": coin,
        "trials": trials,
        "seed": seed,
        "elapsed_sec": elapsed,
        "baseline_row": {k: b[k] for k in ("wr", "pf", "cl", "dd", "ann", "r_dd")},
        "default_config_gate_ok": base_ok,
        "default_fails": base_fails,
        "random_pass_count": n_ok,
        "dim_fail_counts": dict(dim_fail),
        "dim_fail_rate_given_not_all_pass": dim_rate,
        "top_pair_fail_patterns": pair_fail.most_common(12),
        "best_single_dimension_margins_seen": {k: round(best_margins[k], 4) for k in DIM_KEYS},
        "worst_single_dimension_margins_seen": {k: round(worst_margins[k], 4) for k in DIM_KEYS},
        "best_balanced_by_min_margin": best_min_sample,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--coin", nargs="*", default=["LINK", "ORDI"])
    ap.add_argument("--trials", type=int, default=100)
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument(
        "--out",
        type=str,
        default=str(ROOT / "outputs" / "per_coin_opt" / "gate_direction_link_ordi.json"),
    )
    args = ap.parse_args()

    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    report: list[dict] = []
    for coin in [c.strip().upper() for c in args.coin]:
        if coin not in BASELINE:
            raise SystemExit(f"no baseline: {coin}")
        print(f"=== {coin} trials={args.trials} ===", flush=True)
        report.append(diag_coin(coin, int(args.trials), int(args.seed) + hash(coin) % 997))

    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"WROTE {out_path}", flush=True)

    # 简短方向提示
    for block in report:
        coin = block["coin"]
        rates = block["dim_fail_rate_given_not_all_pass"]
        ranked = sorted(rates.items(), key=lambda x: -x[1])
        print(
            f"[{coin}] 随机样本全过: {block['random_pass_count']}/{block['trials']}; "
            f"失败时最常卡: {ranked[0][0]}({ranked[0][1]:.0%}), {ranked[1][0]}({ranked[1][1]:.0%})",
            flush=True,
        )
        bm = block["best_single_dimension_margins_seen"]
        print(
            f"[{coin}] 单维「天花板」余量(越大越好): WR={bm['WR']:.2f} PF={bm['PF']:.2f} "
            f"CL={bm['CL']:.1f} DD={bm['DD']:.2f} ANN={bm['ANN']:.1f} RDD={bm['RDD']:.1f}",
            flush=True,
        )


if __name__ == "__main__":
    main()
