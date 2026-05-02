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
from run_24_dc_baseline_gate import BASELINE, check_gates  # noqa: E402
from run_v5 import run_coin as run_coin_v5  # noqa: E402


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _score(row: dict[str, Any], base_edge: float, base_vol: float, base_trail: float, base_rr: float, base_cd: int) -> tuple:
    m = row["metrics"]
    ok = bool(row["ok"])
    fails = row.get("fails") or []
    dist = (
        abs(float(row["edge_threshold"]) - base_edge)
        + abs(float(row["volume_ratio_max"]) - base_vol) * 0.05
        + abs(float(row["trailing_step"]) - base_trail) * 0.1
        + abs(float(row["max_rr"]) - base_rr) * 0.02
        + abs(int(row["cooldown_bars"]) - base_cd) * 0.001
    )
    return (
        0 if ok else 1,
        len(fails),
        -float(m.get("wr", 0.0) or 0.0),
        -float(m.get("pf", 0.0) or 0.0),
        float(m.get("dd_pct", 1e9) or 1e9),
        -float(m.get("ann_pct", -1e9) or -1e9),
        dist,
    )


def main() -> int:
    coin = "ETH"
    sym = "ETHUSDT"
    baseline = BASELINE[coin]
    cfg_path = ROOT / "config" / "strategies" / "eth02_golden.json"
    cfg = _load_json(cfg_path)

    sig = cfg.get("signal") or {}
    ex = cfg.get("exit_rules") or {}
    base_edge = float(sig.get("edge_threshold", 0.0035) or 0.0035)
    base_vol = float(sig.get("volume_ratio_max", 0.15) or 0.15)
    base_trail = float(ex.get("trailing_step", 0.15) or 0.15)
    base_rr = float(ex.get("max_rr", 1.8) or 1.8)
    base_cd = int(ex.get("cooldown_bars", 30) or 30)

    df = pl.read_parquet(ROOT / "data" / "eth_futures_3m_4y.parquet")
    ind = precompute(df)
    precomp = (df, ind)

    edge_vals = sorted(set(round(v, 7) for v in [base_edge - 0.0001, base_edge, base_edge + 0.0001]))
    vol_vals = sorted(set(round(v, 3) for v in [base_vol - 0.01, base_vol, base_vol + 0.01]))
    trail_vals = sorted(set(round(v, 3) for v in [base_trail, base_trail + 0.01]))
    rr_vals = sorted(set(round(v, 3) for v in [base_rr, base_rr + 0.1]))
    cd_vals = sorted(set(int(v) for v in [base_cd, base_cd + 5] if v > 0))

    rows: list[dict[str, Any]] = []
    combos = list(itertools.product(edge_vals, vol_vals, trail_vals, rr_vals, cd_vals))
    total = len(combos)
    for idx, (edge, vol, trail, rr, cd) in enumerate(combos, start=1):
        cfg2 = json.loads(json.dumps(cfg))
        cfg2.setdefault("signal", {})
        cfg2.setdefault("exit_rules", {})
        cfg2["signal"]["edge_threshold"] = float(edge)
        cfg2["signal"]["volume_ratio_max"] = float(max(0.05, min(1.0, vol)))
        cfg2["exit_rules"]["trailing_step"] = float(max(0.05, trail))
        cfg2["exit_rules"]["max_rr"] = float(max(0.5, rr))
        cfg2["exit_rules"]["cooldown_bars"] = int(cd)

        m = run_coin_v5(coin, verbose=False, cfg=cfg2, precomputed=precomp)
        ok, fails = check_gates(coin, m, baseline)
        rows.append(
            {
                "symbol": sym,
                "edge_threshold": cfg2["signal"]["edge_threshold"],
                "volume_ratio_max": cfg2["signal"]["volume_ratio_max"],
                "trailing_step": cfg2["exit_rules"]["trailing_step"],
                "max_rr": cfg2["exit_rules"]["max_rr"],
                "cooldown_bars": cfg2["exit_rules"]["cooldown_bars"],
                "ok": bool(ok),
                "fails": list(fails or []),
                "metrics": m,
            }
        )
        if idx % 10 == 0 or idx == total:
            print(f"progress {idx}/{total}", flush=True)

    rows.sort(key=lambda r: _score(r, base_edge, base_vol, base_trail, base_rr, base_cd))
    best = rows[0]

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_dir = ROOT / "outputs" / "eth_lab_opt"
    out_path = out_dir / f"eth_lab_opt_{stamp}.json"
    top10 = rows[:10]
    _write_json(
        out_path,
        {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "scope": "ETH lab optimization around golden config",
            "baseline_gate": baseline,
            "base_params": {
                "edge_threshold": base_edge,
                "volume_ratio_max": base_vol,
                "trailing_step": base_trail,
                "max_rr": base_rr,
                "cooldown_bars": base_cd,
            },
            "searched": {
                "edge_values": edge_vals,
                "volume_values": vol_vals,
                "trailing_values": trail_vals,
                "max_rr_values": rr_vals,
                "cooldown_values": cd_vals,
                "total": len(rows),
            },
            "best": best,
            "top10": top10,
        },
    )

    candidate_cfg = json.loads(json.dumps(cfg))
    candidate_cfg["signal"]["edge_threshold"] = float(best["edge_threshold"])
    candidate_cfg["signal"]["volume_ratio_max"] = float(best["volume_ratio_max"])
    candidate_cfg["exit_rules"]["trailing_step"] = float(best["trailing_step"])
    candidate_cfg["exit_rules"]["max_rr"] = float(best["max_rr"])
    candidate_cfg["exit_rules"]["cooldown_bars"] = int(best["cooldown_bars"])
    candidate_path = ROOT / "config" / "strategies_candidates" / f"eth02_candidate_lab_opt_{stamp}.json"
    _write_json(candidate_path, candidate_cfg)

    print(
        json.dumps(
            {
                "ok": True,
                "out": str(out_path),
                "candidate": str(candidate_path),
                "best_ok": best["ok"],
                "best_wr_pct": round(float(best["metrics"].get("wr", 0.0) or 0.0) * 100.0, 2),
                "best_pf": round(float(best["metrics"].get("pf", 0.0) or 0.0), 2),
                "best_ann_pct": round(float(best["metrics"].get("ann_pct", 0.0) or 0.0), 1),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

