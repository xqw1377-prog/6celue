from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5
from run_24_dc_baseline_gate import BASELINE, evaluate_gates_two_layer


def _iso_to_ms(iso: str) -> int:
    dt = datetime.fromisoformat(str(iso))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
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


def _slice_last_days(df: pl.DataFrame, end_ms: int, days: int) -> pl.DataFrame:
    if days <= 0:
        return df
    start_ms = int(end_ms - days * 86400 * 1000)
    return df.filter(pl.col("timestamp") >= start_ms)


def _pick_metrics(m: dict[str, Any] | None) -> dict[str, Any]:
    if not m:
        return {}
    return {
        "n_trades": int(m.get("n_trades", 0) or 0),
        "wr_pct": round(float(m.get("wr", 0.0) or 0.0) * 100.0, 2),
        "pf": round(float(m.get("pf", 0.0) or 0.0), 4),
        "max_cl": int(m.get("max_cl", 0) or 0),
        "dd_pct": round(float(m.get("dd_pct", 0.0) or 0.0), 4),
        "ann_pct": round(float(m.get("ann_pct", 0.0) or 0.0), 2),
        "r_dd": round(float(m.get("r_dd", 0.0) or 0.0), 4),
        "years": float(m.get("years", 0.0) or 0.0),
    }


def _delta_vs_baseline(actual: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    return {
        "wr_pct": round(float(actual.get("wr_pct", 0.0)) - float(b["wr"]), 4),
        "pf": round(float(actual.get("pf", 0.0)) - float(b["pf"]), 6),
        "max_cl": int(actual.get("max_cl", 0)) - int(b["cl"]),
        "dd_pct": round(float(actual.get("dd_pct", 0.0)) - float(b["dd"]), 6),
        "ann_pct": round(float(actual.get("ann_pct", 0.0)) - float(b["ann"]), 4),
        "r_dd": round(float(actual.get("r_dd", 0.0)) - float(b["r_dd"]), 6),
    }


def _eval_gate(m: dict[str, Any], b: dict[str, Any], *, eps_rdd: float) -> dict[str, Any]:
    ev = evaluate_gates_two_layer(
        str(b.get("coin") or ""),
        {"wr": float(m.get("wr_pct", 0.0)) / 100.0, "pf": m.get("pf"), "max_cl": m.get("max_cl"), "dd_pct": m.get("dd_pct"), "ann_pct": m.get("ann_pct"), "r_dd": m.get("r_dd")},
        b,
        eps_profit={"wr": 0.0, "pf": 0.0, "ann": 0.0, "r_dd": float(eps_rdd)},
    )
    return {
        "ok": bool(ev.get("ok")),
        "rigorous_ok": bool(ev.get("rigorous_ok")),
        "profit_ok": bool(ev.get("profit_ok")),
        "rigorous_fails": ev.get("rigorous_fails") or [],
        "profit_fails": ev.get("profit_fails") or [],
        "near_miss": ev.get("near_miss") or [],
        "eps_profit": ev.get("eps_profit") or {},
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--coins", type=str, default="ETH,FET,AVAX,LINK")
    ap.add_argument(
        "--cutoff-baseline-json",
        type=str,
        default="docs/baselines/run24_baseline_20260424_014733.json",
    )
    ap.add_argument("--windows-days", type=str, default="90,180,365")
    ap.add_argument("--out", type=str, default="")
    args = ap.parse_args()

    cutoff_path = (ROOT / Path(str(args.cutoff_baseline_json))).resolve()
    if not cutoff_path.exists():
        raise FileNotFoundError(f"cutoff baseline json not found: {cutoff_path}")
    cutoffs = _load_cutoffs(cutoff_path)

    coins = [c.strip().upper() for c in str(args.coins).split(",") if c.strip()]
    coins = [c for c in coins if c in BASELINE and c in run_v5.COIN_MAP]
    if not coins:
        raise SystemExit("No valid coins selected.")

    windows = []
    for s in str(args.windows_days).split(","):
        s2 = str(s).strip()
        if not s2:
            continue
        try:
            windows.append(int(float(s2)))
        except Exception:
            pass
    windows = sorted({w for w in windows if w > 0})

    t0 = time.time()
    rows: list[dict[str, Any]] = []
    for coin in coins:
        b = dict(BASELINE[coin])
        b["coin"] = coin
        mx = int(cutoffs.get(coin, 0) or 0)
        parquet_path = ROOT / "data" / run_v5.COIN_MAP[coin][1]
        df = _load_df_upto(parquet_path, mx)
        ind = run_v5.precompute(df)
        m_full = run_v5.run_coin(coin, verbose=False, precomputed=(df, ind))
        actual = _pick_metrics(m_full)
        vpe_diag = (m_full or {}).get("vpe_diag") or {}
        universe_diag = (m_full or {}).get("universe_diag") or {}

        strict_eval = _eval_gate(actual, b, eps_rdd=0.0) if actual else {}
        relaxed_eval = _eval_gate(actual, b, eps_rdd=0.1) if actual else {}

        per_window: list[dict[str, Any]] = []
        for d in windows:
            dfw = _slice_last_days(df, mx if mx > 0 else int(df.select(pl.col("timestamp").max()).item()), d)
            if len(dfw) < 600:
                per_window.append({"days": d, "skipped": True, "reason": "too_few_bars"})
                continue
            mw = run_v5.run_coin(coin, verbose=False, precomputed=(dfw, run_v5.precompute(dfw)))
            per_window.append({"days": d, "metrics": _pick_metrics(mw)})

        rows.append(
            {
                "coin": coin,
                "tier": b.get("tier"),
                "cutoff_data_max_utc": datetime.fromtimestamp(mx / 1000, tz=timezone.utc).isoformat() if mx > 0 else "",
                "baseline_thresholds": {
                    "wr_pct": float(b["wr"]),
                    "pf": float(b["pf"]),
                    "max_cl": int(b["cl"]),
                    "dd_pct": float(b["dd"]),
                    "ann_pct": float(b["ann"]),
                    "r_dd": float(b["r_dd"]),
                },
                "actual": actual,
                "delta_vs_thresholds": _delta_vs_baseline(actual, b) if actual else {},
                "gate_strict": strict_eval,
                "gate_relaxed_rdd_0p1": relaxed_eval,
                "windows": per_window,
                "vpe_diag_brief": {
                    "input_signals": int(vpe_diag.get("input_signals", 0) or 0),
                    "kept_signals": int(vpe_diag.get("kept_signals", 0) or 0),
                    "wall_hit_keep": int(vpe_diag.get("wall_hit_keep", 0) or 0),
                    "trend_push_block": int(vpe_diag.get("trend_push_block", 0) or 0),
                    "vacuum_wait_block": int(vpe_diag.get("vacuum_wait_block", 0) or 0),
                    "fallback_keep": int(vpe_diag.get("fallback_keep", 0) or 0),
                    "recheck_block": int(vpe_diag.get("recheck_block", 0) or 0),
                },
                "universe_diag": universe_diag,
            }
        )

    payload = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "cutoff_baseline_json": str(cutoff_path.as_posix()),
        "coins": coins,
        "windows_days": windows,
        "elapsed_sec": round(time.time() - t0, 2),
        "rows": rows,
    }

    stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_path = Path(str(args.out).strip() or f"docs/baselines/gate_near_miss_diagnosis_{stamp}.json")
    out_path = (ROOT / out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
