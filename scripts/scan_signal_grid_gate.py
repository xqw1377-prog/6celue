from __future__ import annotations

import argparse
import copy
import json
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


def _pick_metrics(m: dict[str, Any] | None) -> dict[str, Any]:
    if not m:
        return {}
    return {
        "n_trades": int(m.get("n_trades", 0) or 0),
        "wr_pct": round(float(m.get("wr", 0.0) or 0.0) * 100.0, 2),
        "pf": round(float(m.get("pf", 0.0) or 0.0), 4),
        "max_cl": int(m.get("max_cl", 99) or 99),
        "dd_pct": round(float(m.get("dd_pct", 999.0) or 999.0), 4),
        "ann_pct": round(float(m.get("ann_pct", 0.0) or 0.0), 2),
        "r_dd": round(float(m.get("r_dd", 0.0) or 0.0), 4),
        "years": float(m.get("years", 0.0) or 0.0),
    }


def _parse_float_list(s: str) -> list[float]:
    out: list[float] = []
    for part in str(s).split(","):
        part = part.strip()
        if not part:
            continue
        out.append(float(part))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--coin", type=str, required=True)
    ap.add_argument("--cutoff-baseline-json", type=str, default="docs/baselines/run24_baseline_20260424_014733.json")
    ap.add_argument("--edge-grid", type=str, default="")
    ap.add_argument("--volmax-grid", type=str, default="")
    ap.add_argument("--omega-high-grid", type=str, default="")
    ap.add_argument("--eps-rdd", type=float, default=0.1)
    ap.add_argument("--min-trades", type=int, default=200)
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

    base_sig = base_cfg["signal"]
    edges = _parse_float_list(args.edge_grid) if args.edge_grid else [float(base_sig["edge_threshold"]) * x for x in (0.9, 1.0, 1.1)]
    volmaxs = _parse_float_list(args.volmax_grid) if args.volmax_grid else [max(0.2, float(base_sig["volume_ratio_max"]) - 0.1), float(base_sig["volume_ratio_max"]), min(0.95, float(base_sig["volume_ratio_max"]) + 0.1)]
    omega_highs = _parse_float_list(args.omega_high_grid) if args.omega_high_grid else [float(base_sig["omega_range"][1]) - 1.0, float(base_sig["omega_range"][1]), float(base_sig["omega_range"][1]) + 1.0]

    base_m = run_v5.run_coin(coin, verbose=False, cfg=base_cfg, precomputed=(df, ind))
    base_metrics = _pick_metrics(base_m)

    rows: list[dict[str, Any]] = []
    for edge in edges:
        for volmax in volmaxs:
            for omega_high in omega_highs:
                cfg = copy.deepcopy(base_cfg)
                cfg["signal"]["edge_threshold"] = float(edge)
                cfg["signal"]["volume_ratio_max"] = float(volmax)
                cfg["signal"]["omega_range"][1] = float(omega_high)
                if float(cfg["signal"]["omega_range"][1]) <= float(cfg["signal"]["omega_range"][0]) + 0.2:
                    continue
                m = run_v5.run_coin(coin, verbose=False, cfg=cfg, precomputed=(df, ind))
                met = _pick_metrics(m)
                if not met or int(met["n_trades"]) < int(args.min_trades):
                    continue
                ev = evaluate_gates_two_layer(
                    coin,
                    m,
                    b,
                    eps_profit={"wr": 0.0, "pf": 0.0, "ann": 0.0, "r_dd": float(args.eps_rdd)},
                )
                fails = list(ev["rigorous_fails"]) + list(ev["profit_fails"])
                rows.append(
                    {
                        "trial": {"edge": float(edge), "vol_max": float(volmax), "omega_high": float(omega_high)},
                        "metrics": met,
                        "ok": bool(ev["ok"]),
                        "rigorous_ok": bool(ev["rigorous_ok"]),
                        "profit_ok": bool(ev["profit_ok"]),
                        "fails": fails,
                        "near_miss": ev.get("near_miss") or [],
                    }
                )

    rows_sorted = sorted(rows, key=lambda r: (not bool(r["ok"]), -float(r["metrics"]["ann_pct"]), float(r["metrics"]["dd_pct"])))
    best_ok = next((r for r in rows_sorted if r.get("ok")), None)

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
        "eps_profit": {"r_dd": float(args.eps_rdd)},
        "base_metrics": base_metrics,
        "best_ok": best_ok,
        "rows": rows_sorted,
    }

    stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_path = Path(str(args.out).strip() or f"docs/baselines/signal_grid_{coin}_{stamp}.json")
    out_path = (ROOT / out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}", flush=True)
    if best_ok:
        print(json.dumps({"best_ok": {"trial": best_ok["trial"], "metrics": best_ok["metrics"], "near_miss": best_ok["near_miss"]}}, ensure_ascii=False), flush=True)
    else:
        top = rows_sorted[0] if rows_sorted else None
        print(json.dumps({"best_any": top}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

