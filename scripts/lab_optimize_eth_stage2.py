from __future__ import annotations

import itertools
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.backtest import precompute  # noqa: E402
from run_v5 import run_coin as run_coin_v5  # noqa: E402


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def main() -> int:
    logging.disable(logging.CRITICAL)
    cfg = _load_json(ROOT / "config" / "strategies" / "eth02_golden.json")
    sig = cfg["signal"]
    ex = cfg["exit_rules"]
    base = {"wr": 0.7668, "pf": 10.31, "cl": 3, "dd": 5.2, "ann": 84.9, "rdd": 16.3}

    edge0 = float(sig["edge_threshold"])
    vol0 = float(sig["volume_ratio_max"])
    trail0 = float(ex["trailing_step"])
    rr0 = float(ex["max_rr"])
    cd0 = int(ex["cooldown_bars"])
    atr0 = float(ex["atr_sl_multiplier"])

    edge_vals = sorted(set(round(v, 7) for v in [edge0, edge0 + 0.0001] if v > 0))
    vol_vals = sorted(set(round(v, 3) for v in [vol0, vol0 + 0.01]))
    trail_vals = sorted(set(round(v, 3) for v in [trail0, trail0 + 0.01]))
    rr_vals = sorted(set(round(v, 3) for v in [rr0, rr0 + 0.1]))
    cd_vals = sorted(set(int(v) for v in [cd0, cd0 + 5] if v > 0))
    atr_vals = [atr0]

    df = pl.read_parquet(ROOT / "data" / "eth_futures_3m_4y.parquet")
    ind = precompute(df)
    precomp = (df, ind)

    combos = list(itertools.product(edge_vals, vol_vals, trail_vals, rr_vals, cd_vals, atr_vals))
    total = len(combos)
    feasible: list[dict[str, Any]] = []
    all_rows: list[dict[str, Any]] = []
    for i, (edge, vol, trail, rr, cd, atr) in enumerate(combos, start=1):
        c = json.loads(json.dumps(cfg))
        c["signal"]["edge_threshold"] = float(edge)
        c["signal"]["volume_ratio_max"] = float(max(0.05, min(1.0, vol)))
        c["exit_rules"]["trailing_step"] = float(max(0.05, trail))
        c["exit_rules"]["max_rr"] = float(max(0.5, rr))
        c["exit_rules"]["cooldown_bars"] = int(cd)
        c["exit_rules"]["atr_sl_multiplier"] = float(max(1.0, atr))
        m = run_coin_v5("ETH", verbose=False, cfg=c, precomputed=precomp)

        wr = float(m.get("wr", 0.0) or 0.0)
        pf = float(m.get("pf", 0.0) or 0.0)
        cl = int(m.get("max_cl", 999) or 999)
        dd = float(m.get("dd_pct", 1e9) or 1e9)
        ann = float(m.get("ann_pct", -1e9) or -1e9)
        rdd = float(m.get("r_dd", -1e9) or -1e9)
        improved = {
            "wr_up": wr > base["wr"],
            "pf_up": pf > base["pf"],
            "ann_up": ann > base["ann"],
            "rdd_up": rdd > base["rdd"],
        }
        improved_count = sum(1 for v in improved.values() if v)
        safe = (cl <= base["cl"]) and (dd <= base["dd"])
        row = {
            "edge_threshold": edge,
            "volume_ratio_max": vol,
            "trailing_step": trail,
            "max_rr": rr,
            "cooldown_bars": cd,
            "atr_sl_multiplier": atr,
            "wr_pct": round(wr * 100.0, 2),
            "pf": round(pf, 2),
            "cl": cl,
            "dd_pct": round(dd, 2),
            "ann_pct": round(ann, 2),
            "r_dd": round(rdd, 2),
            "safe_cl_dd": safe,
            "improved": improved,
            "improved_count": improved_count,
        }
        all_rows.append(row)
        if safe and improved_count >= 3:
            feasible.append(row)
        if i % 4 == 0 or i == total:
            print(f"progress {i}/{total}", flush=True)

    feasible.sort(key=lambda r: (-r["improved_count"], -r["wr_pct"], -r["pf"], -r["ann_pct"], -r["r_dd"]))
    all_rows.sort(key=lambda r: (not r["safe_cl_dd"], -r["improved_count"], -r["wr_pct"], -r["pf"]))

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out = ROOT / "outputs" / "eth_lab_opt" / f"eth_stage2_{stamp}.json"
    _write_json(
        out,
        {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "base_metrics": base,
            "search_space": {"total": total, "edge": edge_vals, "vol": vol_vals, "trail": trail_vals, "rr": rr_vals, "cd": cd_vals, "atr": atr_vals},
            "feasible_count": len(feasible),
            "best_feasible": feasible[0] if feasible else None,
            "feasible_top20": feasible[:20],
            "overall_top20": all_rows[:20],
        },
    )
    print(json.dumps({"ok": True, "out": str(out), "feasible_count": len(feasible)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

