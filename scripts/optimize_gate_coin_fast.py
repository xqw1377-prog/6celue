from __future__ import annotations

import argparse
import copy
import json
import random
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl

ROOT = Path(__file__).resolve().parents[1]

import sys

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5
from run_24_dc_baseline_gate import BASELINE, evaluate_gates_two_layer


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


def _load_df_upto(parquet_path: Path, max_ts_ms: int) -> pl.DataFrame:
    if max_ts_ms <= 0:
        return pl.read_parquet(parquet_path)
    return pl.scan_parquet(parquet_path).filter(pl.col("timestamp") <= int(max_ts_ms)).collect()


def _pick_metrics(m: dict[str, Any]) -> dict[str, Any]:
    return {
        "n_trades": int(m.get("n_trades", 0) or 0),
        "wr_pct": float(m.get("wr", 0.0) or 0.0) * 100.0,
        "pf": float(m.get("pf", 0.0) or 0.0),
        "max_cl": int(m.get("max_cl", 99) or 99),
        "dd_pct": float(m.get("dd_pct", 999.0) or 999.0),
        "ann_pct": float(m.get("ann_pct", 0.0) or 0.0),
        "r_dd": float(m.get("r_dd", 0.0) or 0.0),
        "years": float(m.get("years", 0.0) or 0.0),
    }


def _score(m: dict[str, Any]) -> float:
    return float(m["ann_pct"]) * 1.0 + float(m["r_dd"]) * 0.02 + float(m["pf"]) * 0.5 - float(m["dd_pct"]) * 0.2


def _mutate_cfg(base_cfg: dict[str, Any], trial: dict[str, Any]) -> dict[str, Any]:
    cfg = copy.deepcopy(base_cfg)
    sig = cfg["signal"]
    ex = cfg["exit_rules"]

    sig["omega_range"][0] = float(trial["omega_low"])
    sig["omega_range"][1] = float(trial["omega_high"])
    sig["edge_threshold"] = float(trial["edge"])
    sig["volume_ratio_max"] = float(trial["vol_max"])

    ex["atr_sl_multiplier"] = float(trial["atr_sl"])
    ex["trailing_step"] = float(trial["trail"])
    ex["max_rr"] = float(trial["max_rr"])
    ex["cooldown_bars"] = int(trial["cooldown"])
    ex["confirm_bars"] = int(trial["confirm"])
    ex["max_hold_bars"] = int(trial["max_hold"])

    return cfg


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--coin", type=str, required=True)
    ap.add_argument(
        "--cutoff-baseline-json",
        type=str,
        default="docs/baselines/run24_baseline_20260424_014733.json",
    )
    ap.add_argument("--iters", type=int, default=800)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--min-trades", type=int, default=200)
    ap.add_argument("--eps-rdd", type=float, default=0.1)
    ap.add_argument("--topk", type=int, default=15)
    ap.add_argument("--out", type=str, default="")
    args = ap.parse_args()

    coin = str(args.coin).strip().upper()
    if coin not in BASELINE:
        raise SystemExit(f"Unknown coin in BASELINE: {coin}")
    if coin not in run_v5.COIN_MAP:
        raise SystemExit(f"Unknown coin in run_v5.COIN_MAP: {coin}")

    cutoff_path = (ROOT / Path(str(args.cutoff_baseline_json))).resolve()
    cutoffs = _load_cutoffs(cutoff_path)
    mx = int(cutoffs.get(coin, 0) or 0)
    if mx <= 0:
        raise SystemExit(f"No cutoff for coin={coin} in {cutoff_path}")

    parquet_path = ROOT / "data" / run_v5.COIN_MAP[coin][1]
    df = _load_df_upto(parquet_path, mx)
    ind = run_v5.precompute(df)

    base_cfg = run_v5.load_config(coin)
    b = BASELINE[coin]

    rng = random.Random(int(args.seed))

    base_sig = base_cfg["signal"]
    base_ex = base_cfg["exit_rules"]

    omega_low0 = float(base_sig["omega_range"][0])
    omega_high0 = float(base_sig["omega_range"][1])
    edge0 = float(base_sig["edge_threshold"])
    vol0 = float(base_sig["volume_ratio_max"])

    atr0 = float(base_ex["atr_sl_multiplier"])
    trail0 = float(base_ex["trailing_step"])
    maxrr0 = float(base_ex["max_rr"])
    cd0 = int(base_ex["cooldown_bars"])
    cf0 = int(base_ex.get("confirm_bars", 1))
    mh0 = int(base_ex["max_hold_bars"])

    space = {
        "omega_low": sorted({max(0.5, omega_low0 - 0.2), omega_low0, omega_low0 + 0.2, 0.8, 0.9, 1.0, 1.1, 1.2}),
        "omega_high": sorted({max(omega_low0 + 0.5, omega_high0 - 2.0), omega_high0, omega_high0 + 2.0, 5.0, 6.0, 7.0, 8.0, 9.0}),
        "edge": sorted({edge0 * 0.7, edge0 * 0.85, edge0, edge0 * 1.15, edge0 * 1.3, 0.0066, 0.0072, 0.0078, 0.0084}),
        "vol_max": sorted({max(0.2, vol0 - 0.2), vol0, min(0.95, vol0 + 0.2), 0.5, 0.6, 0.7, 0.8}),
        "atr_sl": sorted({max(10.0, atr0 - 6.0), atr0, atr0 + 6.0, 14.0, 16.0, 18.0, 20.0, 22.0, 25.0}),
        "trail": sorted({max(0.08, trail0 - 0.06), trail0, trail0 + 0.06, 0.12, 0.14, 0.16, 0.18, 0.2, 0.22}),
        "max_rr": sorted({max(1.6, maxrr0 - 3.0), maxrr0, maxrr0 + 1.0, 2.0, 3.0, 4.0, 5.0, 7.0, 8.0}),
        "cooldown": sorted({max(5, cd0 - 10), cd0, cd0 + 10, 10, 12, 15, 18, 20, 25}),
        "confirm": sorted({max(1, cf0 - 2), cf0, cf0 + 2, 3, 4, 5, 6}),
        "max_hold": sorted({max(480, mh0 - 720), mh0, mh0 + 720, 960, 1200, 1440, 1920, 2160}),
    }

    def sample_trial() -> dict[str, Any]:
        t = {
            k: rng.choice(v) for k, v in space.items()
        }
        if float(t["omega_high"]) <= float(t["omega_low"]) + 0.2:
            t["omega_high"] = float(t["omega_low"]) + 0.5
        return t

    base_m = run_v5.run_coin(coin, verbose=False, cfg=base_cfg, precomputed=(df, ind))
    base_metrics = _pick_metrics(base_m) if base_m else {}

    best_pass: list[dict[str, Any]] = []
    best_any: list[dict[str, Any]] = []

    t0 = time.time()
    for _ in range(int(args.iters)):
        trial = sample_trial()
        cfg = _mutate_cfg(base_cfg, trial)
        m = run_v5.run_coin(coin, verbose=False, cfg=cfg, precomputed=(df, ind))
        if not m:
            continue
        metrics = _pick_metrics(m)
        if metrics["n_trades"] < int(args.min_trades):
            continue
        ev = evaluate_gates_two_layer(
            coin,
            m,
            b,
            eps_profit={"wr": 0.0, "pf": 0.0, "ann": 0.0, "r_dd": float(args.eps_rdd)},
        )
        fails = list(ev["rigorous_fails"]) + list(ev["profit_fails"])
        rec = {
            "trial": trial,
            "metrics": metrics,
            "gate": {
                "ok": bool(ev["ok"]),
                "rigorous_ok": bool(ev["rigorous_ok"]),
                "profit_ok": bool(ev["profit_ok"]),
                "fails": fails,
                "near_miss": ev.get("near_miss") or [],
            },
            "score": _score(metrics),
        }
        best_any.append(rec)
        best_any.sort(key=lambda x: x["score"], reverse=True)
        del best_any[int(args.topk) :]

        if bool(ev["ok"]):
            best_pass.append(rec)
            best_pass.sort(key=lambda x: x["metrics"]["ann_pct"], reverse=True)
            del best_pass[int(args.topk) :]

    payload = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "coin": coin,
        "cutoff_baseline_json": str(cutoff_path.as_posix()),
        "cutoff_data_max_utc": datetime.fromtimestamp(mx / 1000, tz=timezone.utc).isoformat(),
        "baseline_thresholds": {
            "wr_pct": float(b["wr"]),
            "pf": float(b["pf"]),
            "max_cl": int(b["cl"]),
            "dd_pct": float(b["dd"]),
            "ann_pct": float(b["ann"]),
            "r_dd": float(b["r_dd"]),
        },
        "params": {
            "iters": int(args.iters),
            "seed": int(args.seed),
            "min_trades": int(args.min_trades),
            "eps_rdd": float(args.eps_rdd),
            "topk": int(args.topk),
        },
        "base_cfg_path": str((ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json").as_posix()),
        "base_metrics": base_metrics,
        "best_pass": best_pass,
        "best_any": best_any,
        "elapsed_sec": round(time.time() - t0, 2),
    }

    stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_path = Path(str(args.out).strip() or f"docs/baselines/opt_gate_{coin}_{stamp}.json")
    out_path = (ROOT / out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}", flush=True)
    if best_pass:
        print(f"PASS candidates: {len(best_pass)} (showing top by ann%)", flush=True)
        top = best_pass[0]
        print(json.dumps({"metrics": top["metrics"], "fails": top["gate"]["fails"], "trial": top["trial"]}, ensure_ascii=False), flush=True)
    else:
        print("PASS candidates: 0", flush=True)
        top = best_any[0] if best_any else None
        if top:
            print(json.dumps({"metrics": top["metrics"], "fails": top["gate"]["fails"], "trial": top["trial"]}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

