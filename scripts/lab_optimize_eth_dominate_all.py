from __future__ import annotations

import itertools
import json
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


def _metrics(cfg: dict[str, Any], precomp: tuple[pl.DataFrame, dict[str, Any]]) -> dict[str, Any]:
    return run_coin_v5("ETH", verbose=False, cfg=cfg, precomputed=precomp)


def main() -> int:
    cfg_path = ROOT / "config" / "strategies" / "eth02_golden.json"
    cfg = _load_json(cfg_path)
    sig = cfg["signal"]
    ex = cfg["exit_rules"]

    base = {
        "wr": 0.7668,
        "pf": 10.31,
        "cl": 3,
        "dd": 5.2,
        "ann": 84.9,
        "rdd": 16.3,
    }

    edge0 = float(sig["edge_threshold"])
    vol0 = float(sig["volume_ratio_max"])
    trail0 = float(ex["trailing_step"])
    rr0 = float(ex["max_rr"])
    cd0 = int(ex["cooldown_bars"])
    atr0 = float(ex["atr_sl_multiplier"])

    edge_vals = sorted(set(round(v, 7) for v in [edge0 - 0.0001, edge0, edge0 + 0.0001] if v > 0))
    vol_vals = sorted(set(round(v, 3) for v in [vol0 - 0.01, vol0, vol0 + 0.01]))
    trail_vals = sorted(set(round(v, 3) for v in [trail0, trail0 + 0.01]))
    rr_vals = sorted(set(round(v, 3) for v in [rr0, rr0 + 0.1]))
    cd_vals = sorted(set(int(v) for v in [cd0, cd0 + 5] if v > 0))
    atr_vals = sorted(set(round(v, 3) for v in [atr0, atr0 + 5.0] if v > 0))

    df = pl.read_parquet(ROOT / "data" / "eth_futures_3m_4y.parquet")
    ind = precompute(df)
    precomp = (df, ind)

    combos = list(itertools.product(edge_vals, vol_vals, trail_vals, rr_vals, cd_vals, atr_vals))
    rows: list[dict[str, Any]] = []
    dominates: list[dict[str, Any]] = []
    total = len(combos)
    for i, (edge, vol, trail, rr, cd, atr) in enumerate(combos, start=1):
        c = json.loads(json.dumps(cfg))
        c["signal"]["edge_threshold"] = float(edge)
        c["signal"]["volume_ratio_max"] = float(max(0.05, min(1.0, vol)))
        c["exit_rules"]["trailing_step"] = float(max(0.05, trail))
        c["exit_rules"]["max_rr"] = float(max(0.5, rr))
        c["exit_rules"]["cooldown_bars"] = int(cd)
        c["exit_rules"]["atr_sl_multiplier"] = float(atr)
        m = _metrics(c, precomp)
        row = {
            "edge_threshold": edge,
            "volume_ratio_max": vol,
            "trailing_step": trail,
            "max_rr": rr,
            "cooldown_bars": cd,
            "atr_sl_multiplier": atr,
            "wr_pct": round(float(m.get("wr", 0.0) or 0.0) * 100.0, 2),
            "pf": round(float(m.get("pf", 0.0) or 0.0), 2),
            "cl": int(m.get("max_cl", 999) or 999),
            "dd_pct": round(float(m.get("dd_pct", 0.0) or 0.0), 2),
            "ann_pct": round(float(m.get("ann_pct", 0.0) or 0.0), 2),
            "r_dd": round(float(m.get("r_dd", 0.0) or 0.0), 2),
        }
        rows.append(row)
        ok = (
            (float(m.get("wr", 0.0) or 0.0) > base["wr"])
            and (float(m.get("pf", 0.0) or 0.0) > base["pf"])
            and (int(m.get("max_cl", 999) or 999) <= base["cl"])
            and (float(m.get("dd_pct", 1e9) or 1e9) <= base["dd"])
            and (float(m.get("ann_pct", -1e9) or -1e9) > base["ann"])
            and (float(m.get("r_dd", -1e9) or -1e9) > base["rdd"])
        )
        if ok:
            dominates.append(row)
        if i % 10 == 0 or i == total:
            print(f"progress {i}/{total}", flush=True)

    rows.sort(key=lambda r: (-r["wr_pct"], -r["pf"], r["cl"], r["dd_pct"], -r["ann_pct"], -r["r_dd"]))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out = ROOT / "outputs" / "eth_lab_opt" / f"eth_dominate_all_{stamp}.json"
    _write_json(
        out,
        {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "base_metrics": base,
            "search_space": {
                "edge_values": edge_vals,
                "volume_values": vol_vals,
                "trailing_values": trail_vals,
                "max_rr_values": rr_vals,
                "cooldown_values": cd_vals,
                "atr_values": atr_vals,
                "total": total,
            },
            "dominate_all_count": len(dominates),
            "dominate_all": dominates[:20],
            "top_wr_pf_candidates": rows[:20],
        },
    )
    print(json.dumps({"ok": True, "out": str(out), "dominate_all_count": len(dominates)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

