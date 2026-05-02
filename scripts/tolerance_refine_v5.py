"""
随机精修单币 V5 配置，使 4y baseline 的「容差对比」尽量多项通过（与 scripts/run_4y_baseline_12coins.py 同口径）。

不追求硬表全优于旧值，而是最大化：
  (通过的指标数, -软惩罚)
软惩罚 = 各未通过项上 max(0, |diff|-tol)^2 之和（越小越好）。

用法:
  python scripts/tolerance_refine_v5.py --coin HYPE ENA --iters 200 --report outputs/per_coin_opt/refine_x.json
  python scripts/tolerance_refine_v5.py --coin ORDI --iters 300 --write   # 仅当找到严格更优候选时写回 json
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.backtest import precompute  # noqa: E402

import run_v5  # noqa: E402
from optimize_per_coin_v5_table import apply_params, sample_params  # noqa: E402

# 与 run_4y_baseline_12coins.EXPECTED 一致（扁平化）
COIN_EXPECTED: dict[str, tuple[float, float, int, float, float, float]] = {
    "HYPE": (79.30, 12.46, 3, 5.1, 680.5, 132.2),
    "ENA": (73.99, 17.32, 4, 5.2, 632.4, 120.3),
    "NEAR": (76.01, 13.49, 4, 5.2, 418.3, 80.6),
    "TAO": (78.29, 11.56, 4, 6.3, 625.7, 99.5),
    "LINK": (76.65, 12.40, 4, 6.8, 346.7, 51.2),
    "AAVE": (76.53, 10.68, 5, 5.7, 384.5, 67.3),
    "DOGE": (77.00, 11.28, 4, 5.3, 207.6, 39.0),
    "ADA": (76.17, 10.21, 3, 5.2, 200.4, 38.7),
    "XMR": (77.62, 9.31, 4, 6.8, 390.9, 57.3),
    "SUI": (75.81, 10.92, 4, 8.5, 303.5, 35.7),
    "FET": (78.08, 8.74, 4, 6.8, 397.6, 58.3),
    "ORDI": (79.30, 8.74, 4, 10.0, 427.8, 42.7),
    "SOL": (77.31, 9.61, 3, 5.2, 111.8, 21.6),
    "ETH": (76.43, 10.11, 3, 5.2, 83.5, 16.1),
    "XRP": (77.20, 8.33, 4, 6.5, 246.6, 37.8),
    "LTC": (80.11, 7.04, 3, 5.1, 200.2, 39.5),
    "AVAX": (77.66, 7.59, 4, 9.4, 317.8, 33.7),
    "WLD": (76.73, 8.14, 5, 8.2, 291.4, 35.5),
    "BNB": (75.70, 6.08, 4, 6.7, 291.9, 43.8),
    "OP": (79.60, 5.20, 4, 10.0, 480.0, 48.0),
    "TIA": (80.00, 5.97, 5, 9.2, 437.4, 47.3),
    "RENDER": (78.00, 5.28, 4, 6.5, 235.1, 36.0),
    "BTC": (75.71, 5.18, 3, 7.4, 144.6, 19.6),
    "BCH": (75.38, 5.46, 5, 9.0, 257.9, 28.6),
}

TOLERANCE = {
    "wr_pct": 1.0,
    "pf": 0.5,
    "max_cl": 1,
    "dd_pct": 1.5,
    "ann_pct": 50.0,
    "r_dd": 8.0,
}

KEYS = ("wr_pct", "pf", "max_cl", "dd_pct", "ann_pct", "r_dd")


def _metrics_from_run(m: dict) -> dict[str, float]:
    return {
        "wr_pct": float(m.get("wr", 0.0)) * 100.0,
        "pf": float(m.get("pf", 0.0)),
        "max_cl": float(m.get("max_cl", 0)),
        "dd_pct": float(m.get("dd_pct", 0.0)),
        "ann_pct": float(m.get("ann_pct", 0.0)),
        "r_dd": float(m.get("r_dd", 0.0)),
    }


def _score(actual: dict[str, float], exp_tuple: tuple) -> tuple[int, float, int, list[str]]:
    exp = {
        "wr_pct": exp_tuple[0],
        "pf": exp_tuple[1],
        "max_cl": float(exp_tuple[2]),
        "dd_pct": exp_tuple[3],
        "ann_pct": exp_tuple[4],
        "r_dd": exp_tuple[5],
    }
    n_pass = 0
    pen = 0.0
    fails: list[str] = []
    for k in KEYS:
        a = actual[k]
        e = exp[k]
        tol = TOLERANCE[k]
        diff = abs(a - e)
        if diff <= tol + 1e-9:
            n_pass += 1
        else:
            over = diff - tol
            pen += over * over
            fails.append(k)
    all6 = int(n_pass == 6)
    return (all6, n_pass, -pen, fails)


def _cmp(a: tuple, b: tuple) -> bool:
    """a better than b (lexicographic: all6, n_pass, soft_pen which is third as -pen so larger third is better)."""
    # a,b = (all6, n_pass, neg_pen)
    return a > b


def refine_coin(
    coin: str,
    iters: int,
    rng: random.Random,
    min_trades: int,
) -> dict:
    exp = COIN_EXPECTED[coin]
    base_cfg = run_v5.load_config(coin)
    df = run_v5.load_data(coin)
    ind = precompute(df)
    cache = (df, ind)

    base_m = run_v5.run_coin(coin, verbose=False, cfg=base_cfg, precomputed=cache)
    if not base_m:
        return {"coin": coin, "error": "baseline run failed"}
    base_act = _metrics_from_run(base_m)
    base_sc = _score(base_act, exp)
    mt = max(min_trades, 80, int(base_m.get("n_trades", 0) // 5))

    best_cfg = base_cfg
    best_m = base_m
    best_sc = base_sc
    trials_ok = 0

    t0 = time.time()
    for i in range(iters):
        if i and i % 50 == 0:
            print(
                f"  [{coin}] {i}/{iters} trials_ok={trials_ok} best=(all6={best_sc[0]} n_pass={best_sc[1]})",
                flush=True,
            )
        p = sample_params(base_cfg, rng)
        trial_cfg = apply_params(base_cfg, p)
        m = run_v5.run_coin(coin, verbose=False, cfg=trial_cfg, precomputed=cache)
        if not m or int(m.get("n_trades", 0)) < mt:
            continue
        trials_ok += 1
        act = _metrics_from_run(m)
        sc = _score(act, exp)
        if _cmp(sc, best_sc):
            best_sc = sc
            best_m = m
            best_cfg = trial_cfg

    best_act = _metrics_from_run(best_m)
    _, _, _, base_fails = _score(base_act, exp)
    _, _, _, best_fails = _score(best_act, exp)

    return {
        "coin": coin,
        "iters": iters,
        "trials_ok": trials_ok,
        "elapsed_sec": round(time.time() - t0, 2),
        "min_trades_floor": mt,
        "baseline": {"metrics": base_act, "score": {"all6": base_sc[0], "n_pass": base_sc[1], "neg_soft_pen": base_sc[2]}, "fails": base_fails},
        "best": {
            "metrics": best_act,
            "score": {"all6": best_sc[0], "n_pass": best_sc[1], "neg_soft_pen": best_sc[2]},
            "fails": best_fails,
            "n_trades": int(best_m.get("n_trades", 0)),
        },
        "improved_lex": _cmp(best_sc, base_sc),
        "best_config": best_cfg if _cmp(best_sc, base_sc) else None,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--coin", nargs="+", required=True)
    ap.add_argument("--iters", type=int, default=200)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--min-trades", type=int, default=0)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--report", type=Path, default=None)
    args = ap.parse_args()

    rng = random.Random(args.seed)
    mt = int(args.min_trades) if args.min_trades > 0 else 0

    run_v5.jit_warmup()
    rows: list[dict] = []
    for coin in [c.upper() for c in args.coin]:
        if coin not in COIN_EXPECTED or coin not in run_v5.COIN_MAP:
            print(f"skip unknown coin {coin}", flush=True)
            continue
        print(f"\n==== {coin} iters={args.iters} ====", flush=True)
        r = refine_coin(coin, args.iters, rng, mt)
        rows.append(r)
        print(
            f"  baseline n_pass={r['baseline']['score']['n_pass']} fails={r['baseline']['fails']}",
            flush=True,
        )
        print(
            f"  best     n_pass={r['best']['score']['n_pass']} fails={r['best']['fails']} improved={r.get('improved_lex')}",
            flush=True,
        )
        cfg = r.get("best_config")
        if args.write and cfg is not None:
            path = ROOT / "config" / "strategies" / run_v5.COIN_MAP[coin][0]
            path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"  [write] {path}", flush=True)

    rep = args.report or (ROOT / "outputs" / "per_coin_opt" / f"tolerance_refine_{int(time.time())}.json")
    rep.parent.mkdir(parents=True, exist_ok=True)
    slim = [{k: v for k, v in row.items() if k != "best_config"} for row in rows]
    rep.write_text(json.dumps(slim, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\n报告: {rep.resolve()}", flush=True)


if __name__ == "__main__":
    main()
