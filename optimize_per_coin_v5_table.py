#!/usr/bin/env python3
"""
逐币 V5 回测参数搜索：以「旧指标表」为硬底线，在满足全部门禁的前提下
最大化综合提升（年化、R/DD、WR、PF、压低 DD、压低 CL）。

与 run_v5.py 管线完全一致（edge + VPE + post + bt_v4），利用 run_coin 的
cfg + precomputed 缓存重复利用 ind，加速随机搜索。

用法:
  python -u optimize_per_coin_v5_table.py --coin ADA ETH --iters 400
  python -u optimize_per_coin_v5_table.py --iters 400 --write   # 24 币；写回 config/strategies/

说明: 每次 trial 都是全样本 V5 回测，单币几百次迭代可能需数十分钟到数小时，建议分批跑或减小 --iters。
"""

from __future__ import annotations

import argparse
import copy
import json
import random
import sys
import time
from datetime import datetime
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.backtest import precompute
from run_v5 import COIN_MAP, load_config, load_data, run_coin

# 与 run_24_dc_baseline_gate 中「旧指标表」一致（硬底线）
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


def check_gates(m: dict, b: dict) -> tuple[bool, list[str]]:
    fails: list[str] = []
    wr_pct = float(m.get("wr", 0.0)) * 100.0
    if wr_pct + 1e-9 < b["wr"]:
        fails.append(f"WR {wr_pct:.2f}% < {b['wr']:.2f}%")
    if float(m.get("pf", 0.0)) + 1e-9 < b["pf"]:
        fails.append(f"PF {m.get('pf'):.2f} < {b['pf']:.2f}")
    if int(m.get("max_cl", 99)) > int(b["cl"]):
        fails.append(f"CL {m.get('max_cl')} > {b['cl']}")
    if float(m.get("dd_pct", 999.0)) > float(b["dd"]) + 1e-9:
        fails.append(f"DD% {m.get('dd_pct'):.2f} > {b['dd']:.2f}")
    if float(m.get("ann_pct", 0.0)) + 1e-9 < b["ann"]:
        fails.append(f"年化% {m.get('ann_pct'):.1f} < {b['ann']:.1f}")
    if float(m.get("r_dd", 0.0)) + 1e-9 < b["r_dd"]:
        fails.append(f"R/DD {m.get('r_dd'):.1f} < {b['r_dd']:.1f}")
    return (len(fails) == 0, fails)

OUTPUT_DIR = ROOT / "outputs" / "per_coin_opt"


def _iso_to_ms(iso: str) -> int:
    dt = datetime.fromisoformat(str(iso))
    return int(dt.timestamp() * 1000)


def _load_cutoffs(baseline_json: Path) -> dict[str, int]:
    obj = json.loads(baseline_json.read_text(encoding="utf-8"))
    rows = obj.get("rows") or []
    out: dict[str, int] = {}
    for r in rows:
        coin = str(r.get("coin") or "").strip().upper()
        if not coin:
            continue
        mx = str(r.get("data_max_utc") or "").strip()
        if not mx:
            continue
        out[coin] = _iso_to_ms(mx)
    return out


def _truncate_df(df: pl.DataFrame, max_ts_ms: int | None) -> pl.DataFrame:
    if not max_ts_ms:
        return df
    return df.filter(pl.col("timestamp") <= int(max_ts_ms))


def _pick(rng: random.Random, values: list, base: float | int) -> float | int:
    pool = sorted({type(base)(v) for v in values if v is not None})
    if base not in pool:
        pool.append(base)
    return rng.choice(pool)


def _float_grid(base: float, rng: random.Random, *, rel: tuple[float, ...]) -> float:
    cands = sorted({round(base * m, 6) for m in rel} | {base})
    return float(rng.choice(cands))


def _int_grid(base: int, rng: random.Random, choices: list[int]) -> int:
    pool = sorted({int(x) for x in choices + [base]})
    return int(rng.choice(pool))


def sample_params(base_cfg: dict, rng: random.Random) -> dict:
    sig = base_cfg["signal"]
    ex = base_cfg["exit_rules"]
    ol0 = float(sig["omega_range"][0])
    oh0 = float(sig["omega_range"][1])
    ol = _float_grid(ol0, rng, rel=(0.88, 0.92, 0.96, 1.0, 1.04, 1.08, 1.12, 1.18))
    oh = _float_grid(oh0, rng, rel=(0.92, 0.96, 1.0, 1.03, 1.06, 1.1, 1.15))
    if oh <= ol + 0.15:
        oh = ol + max(0.2, oh0 - ol0)

    vol0 = float(sig["volume_ratio_max"])
    vol = min(1.25, max(0.15, _float_grid(vol0, rng, rel=(0.85, 0.92, 1.0, 1.08, 1.15, 1.25))))

    edge0 = float(sig["edge_threshold"])
    edge = max(0.0015, min(0.012, _float_grid(edge0, rng, rel=(0.85, 0.92, 1.0, 1.08, 1.15))))

    atr0 = float(ex["atr_sl_multiplier"])
    atr = max(8.0, min(45.0, _pick(rng, [12, 14, 15, 16, 18, 20, 22, 25, 28, 30, 35, atr0], atr0)))

    trail0 = float(ex["trailing_step"])
    trail = max(0.12, min(0.45, _float_grid(trail0, rng, rel=(0.85, 0.92, 1.0, 1.1, 1.2))))

    mrr0 = float(ex["max_rr"])
    mrr = float(_pick(rng, [2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 5.5, 6.0, mrr0], mrr0))

    cd0 = int(ex["cooldown_bars"])
    cd = _int_grid(cd0, rng, [5, 8, 10, 12, 15, 20, 25, 30, 35, 40, cd0])

    cf0 = int(ex["confirm_bars"])
    cf = _int_grid(cf0, rng, [1, 2, 3, 4, 5, 6, 8, cf0])

    mh0 = int(ex["max_hold_bars"])
    mh_choices = sorted({480, 720, 960, 1200, 1440, 1920, 2160, 2400, 2880, mh0})
    mh = int(rng.choice([x for x in mh_choices if 300 <= x <= 4000] or [mh0]))

    use_kf = sig.get("kappa_direction_filter", False)
    if rng.random() < 0.12:
        use_kf = not bool(use_kf)

    vpe_jitter = rng.random() < 0.35
    vpe_deltas: dict[str, float] = {}
    if vpe_jitter and base_cfg.get("vpe_profile"):
        for k in ("VPE_V_REV_MIN", "VPE_K_TREND_MIN", "VPE_E_TREND_MIN", "VPE_K_REV_MAX", "VPE_E_REV_MAX"):
            if k in base_cfg["vpe_profile"]:
                try:
                    v0 = float(base_cfg["vpe_profile"][k])
                    vpe_deltas[k] = max(0.2, v0 + rng.uniform(-0.12, 0.12))
                except (TypeError, ValueError):
                    pass

    return {
        "omega_low": ol,
        "omega_high": oh,
        "vol_max": vol,
        "edge": edge,
        "atr_sl": atr,
        "trail": trail,
        "max_rr": mrr,
        "cooldown": cd,
        "confirm": cf,
        "max_hold": mh,
        "use_kf": use_kf,
        "vpe_delta": vpe_deltas,
    }


def apply_params(base_cfg: dict, p: dict) -> dict:
    c = copy.deepcopy(base_cfg)
    c["signal"]["omega_range"] = [p["omega_low"], p["omega_high"]]
    c["signal"]["volume_ratio_max"] = p["vol_max"]
    c["signal"]["edge_threshold"] = p["edge"]
    c["signal"]["kappa_direction_filter"] = bool(p["use_kf"])
    ex = c["exit_rules"]
    ex["atr_sl_multiplier"] = p["atr_sl"]
    ex["trailing_step"] = p["trail"]
    ex["max_rr"] = p["max_rr"]
    ex["cooldown_bars"] = p["cooldown"]
    ex["confirm_bars"] = p["confirm"]
    ex["max_hold_bars"] = p["max_hold"]
    if p.get("vpe_delta"):
        vp = c.setdefault("vpe_profile", {})
        for k, v in p["vpe_delta"].items():
            vp[k] = round(v, 4)
    return c


def noticeably_better(m: dict, b: dict) -> bool:
    """在已不低于表的前提下，是否至少有一项「肉眼可见」的增强。"""
    return bool(
        float(m["ann_pct"]) >= b["ann"] + max(12.0, abs(b["ann"]) * 0.018)
        or float(m["wr"]) * 100.0 >= b["wr"] + 0.35
        or float(m["pf"]) >= b["pf"] + 0.22
        or float(m["r_dd"]) >= b["r_dd"] + 1.8
        or int(m["max_cl"]) < int(b["cl"])
        or float(m["dd_pct"]) <= b["dd"] - 0.25
    )


def uplift_score(m: dict, b: dict) -> float:
    """在已满足门禁时，数值越大表示「相对表的提升」越明显。"""
    return (
        (float(m["ann_pct"]) - b["ann"]) / max(80.0, abs(b["ann"])) * 120.0
        + (float(m["r_dd"]) - b["r_dd"]) * 3.5
        + (float(m["wr"]) * 100.0 - b["wr"]) * 4.0
        + (float(m["pf"]) - b["pf"]) * 5.0
        + (b["dd"] - float(m["dd_pct"])) * 6.0
        + (int(b["cl"]) - int(m["max_cl"])) * 15.0
    )


def optimize_one_coin(
    coin: str,
    iters: int,
    rng: random.Random,
    min_trades: int,
    require_noticeable: bool,
    cutoffs: dict[str, int] | None,
) -> dict:
    b = BASELINE[coin]
    base_cfg = load_config(coin)
    df = load_data(coin)
    df = _truncate_df(df, (cutoffs or {}).get(coin))
    ind = precompute(df)
    cache = (df, ind)

    print(f"  [{coin}] 全样本回测 baseline（磁盘配置）...", flush=True)
    base_m = run_coin(coin, verbose=False, cfg=base_cfg, precomputed=cache)
    if not base_m:
        return {"coin": coin, "error": "baseline run_coin failed", "baseline_table": b}

    mt = max(min_trades, 100, int(base_m.get("n_trades", 0) // 4))

    best_cfg: dict | None = None
    best_m: dict | None = None
    best_uplift = -1e18
    feasible_count = 0

    t0 = time.time()
    for i in range(iters):
        if i > 0 and i % 40 == 0:
            dt = time.time() - t0
            print(
                f"  [{coin}] progress {i}/{iters} feas={feasible_count} best_uplift={best_uplift:.2f} ({dt:.0f}s)",
                flush=True,
            )
        p = sample_params(base_cfg, rng)
        trial_cfg = apply_params(base_cfg, p)
        m = run_coin(coin, verbose=False, cfg=trial_cfg, precomputed=cache)
        if not m or int(m.get("n_trades", 0)) < mt:
            continue
        ok, _ = check_gates(m, b)
        if not ok:
            continue
        if require_noticeable and not noticeably_better(m, b):
            continue
        feasible_count += 1
        u = uplift_score(m, b)
        if u > best_uplift:
            best_uplift = u
            best_m = m
            best_cfg = trial_cfg

    elapsed = time.time() - t0
    base_ok, base_fails = check_gates(base_m, b)

    return {
        "coin": coin,
        "baseline_table": b,
        "baseline_run": {
            "wr_pct": round(float(base_m["wr"]) * 100, 2),
            "pf": base_m["pf"],
            "max_cl": base_m["max_cl"],
            "dd_pct": base_m["dd_pct"],
            "ann_pct": base_m["ann_pct"],
            "r_dd": base_m["r_dd"],
            "n_trades": base_m["n_trades"],
            "gates_ok_vs_table": base_ok,
            "gate_fails": base_fails,
        },
        "best": None
        if best_cfg is None
        else {
            "noticeable_vs_table": noticeably_better(best_m, b),
            "uplift_score": best_uplift,
            "metrics": {
                "wr_pct": round(float(best_m["wr"]) * 100, 2),
                "pf": best_m["pf"],
                "max_cl": best_m["max_cl"],
                "dd_pct": best_m["dd_pct"],
                "ann_pct": best_m["ann_pct"],
                "r_dd": best_m["r_dd"],
                "n_trades": best_m["n_trades"],
            },
            "delta_vs_table": {
                "d_wr": round(float(best_m["wr"]) * 100 - b["wr"], 2),
                "d_pf": round(float(best_m["pf"]) - b["pf"], 3),
                "d_cl": int(best_m["max_cl"]) - int(b["cl"]),
                "d_dd": round(float(best_m["dd_pct"]) - b["dd"], 2),
                "d_ann": round(float(best_m["ann_pct"]) - b["ann"], 1),
                "d_rdd": round(float(best_m["r_dd"]) - b["r_dd"], 1),
            },
        },
        "feasible_samples": feasible_count,
        "iters": iters,
        "elapsed_sec": round(elapsed, 2),
        "best_config": best_cfg,
    }


def write_strategy_json(coin: str, cfg: dict) -> Path:
    fname = COIN_MAP[coin][0]
    path = ROOT / "config" / "strategies" / fname
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
        f.write("\n")
    return path


def main() -> None:
    ap = argparse.ArgumentParser(description="Per-coin V5 optimizer vs baseline table")
    ap.add_argument("--coin", nargs="*", help="Coins (default: all 24 in BASELINE)")
    ap.add_argument(
        "--iters",
        type=int,
        default=280,
        help="Random trials per coin (单次 run_v5 全样本较慢，建议先 200–400 试跑)",
    )
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--min-trades", type=int, default=0, help="0 = auto from baseline run")
    ap.add_argument(
        "--require-noticeable",
        action="store_true",
        help="仅把「相对旧表有明显提升」的候选计入可行（更严，可能长时间无解）",
    )
    ap.add_argument("--write", action="store_true", help="Write best json to config/strategies/")
    ap.add_argument("--report", type=str, default="", help="Write summary json to this path")
    ap.add_argument(
        "--cutoff-baseline",
        type=str,
        default="",
        help="Optional run24 baseline json; if set, truncate data to per-coin data_max_utc before optimizing",
    )
    args = ap.parse_args()

    coins = [c.upper() for c in args.coin] if args.coin else sorted(BASELINE.keys())
    coins = [c for c in coins if c in BASELINE and c in COIN_MAP]
    if not coins:
        print("No valid coins", file=sys.stderr)
        sys.exit(1)

    rng = random.Random(args.seed)
    min_trades = int(args.min_trades) if args.min_trades > 0 else 0
    cutoffs = _load_cutoffs(Path(args.cutoff_baseline).resolve()) if str(args.cutoff_baseline).strip() else None

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    all_rows: list[dict] = []

    from run_v5 import jit_warmup

    print("[warmup] jit...", flush=True)
    jit_warmup()
    print("[warmup] ok", flush=True)

    for coin in coins:
        mt = min_trades
        print(f"\n{'='*60}\n[{coin}] iters={args.iters} min_trades={mt or 'auto'}\n{'='*60}", flush=True)
        r = optimize_one_coin(coin, args.iters, rng, mt, args.require_noticeable, cutoffs)
        all_rows.append(r)
        br = r.get("baseline_run", {})
        print(
            f"  当前配置 vs 表: WR={br.get('wr_pct')}% gates_ok={br.get('gates_ok_vs_table')} "
            f"feasible_in_search={r.get('feasible_samples', 0)} time={r.get('elapsed_sec')}s",
            flush=True,
        )
        if r.get("best"):
            d = r["best"]["delta_vs_table"]
            nb = r["best"].get("noticeable_vs_table", False)
            print(
                f"  最优 vs 表: ΔWR={d['d_wr']:+.2f} ΔPF={d['d_pf']:+.3f} ΔCL={d['d_cl']:+} "
                f"ΔDD={d['d_dd']:+.2f} ΔAnn={d['d_ann']:+.1f} ΔR/DD={d['d_rdd']:+.1f} | uplift={r['best']['uplift_score']:.2f} "
                f"明显增强={'是' if nb else '否'}",
                flush=True,
            )
            if args.write and r.get("best_config"):
                p = write_strategy_json(coin, r["best_config"])
                print(f"  [write] {p}", flush=True)
        else:
            print("  未找到满足「不低于旧表」的候选，可增大 --iters 或放宽搜索空间", flush=True)

    rep_path = Path(args.report) if args.report else OUTPUT_DIR / f"per_coin_opt_{int(time.time())}.json"
    rep_path.parent.mkdir(parents=True, exist_ok=True)
    slim = []
    for r in all_rows:
        row = {k: v for k, v in r.items() if k != "best_config"}
        slim.append(row)
    with open(rep_path, "w", encoding="utf-8") as f:
        json.dump(slim, f, indent=2, ensure_ascii=False)
    print(f"\n报告已写: {rep_path.resolve()}", flush=True)


if __name__ == "__main__":
    main()
