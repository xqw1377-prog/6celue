from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import numpy as np


NUM_FACTORS = [
    "open_omega",
    "open_v_ratio",
    "open_k_ratio",
    "open_e_ratio",
    "open_vol_ratio",
    "open_kappa_mom5",
    "open_atr",
    "open_adx",
    "open_pdi",
    "open_mdi",
    "open_ema50",
    "open_ema200",
    "open_ema200_slope_pct",
    "open_h_max_4h",
    "open_l_min_4h",
]


def _to_float(v: Any) -> float:
    try:
        x = float(v)
        if np.isnan(x) or np.isinf(x):
            return 0.0
        return x
    except Exception:
        return 0.0


def _ks_stat(a: np.ndarray, b: np.ndarray) -> float:
    if len(a) == 0 or len(b) == 0:
        return 0.0
    av = np.sort(a)
    bv = np.sort(b)
    allv = np.sort(np.unique(np.concatenate([av, bv])))
    cdfa = np.searchsorted(av, allv, side="right") / len(av)
    cdfb = np.searchsorted(bv, allv, side="right") / len(bv)
    return float(np.max(np.abs(cdfa - cdfb)))


def _quantiles(x: np.ndarray) -> dict[str, float]:
    if len(x) == 0:
        return {"q10": 0.0, "q25": 0.0, "q50": 0.0, "q75": 0.0, "q90": 0.0}
    return {
        "q10": float(np.quantile(x, 0.10)),
        "q25": float(np.quantile(x, 0.25)),
        "q50": float(np.quantile(x, 0.50)),
        "q75": float(np.quantile(x, 0.75)),
        "q90": float(np.quantile(x, 0.90)),
    }


def _safe_div(a: float, b: float) -> float:
    if abs(b) < 1e-12:
        return 0.0
    return a / b


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--input",
        default="outputs/v8_loss_trades/eth_loss_trades_20220426_20260426.json",
    )
    ap.add_argument("--out-dir", default="outputs/v8_loss_trades")
    args = ap.parse_args()

    in_path = Path(args.input)
    obj = json.loads(in_path.read_text(encoding="utf-8"))
    profit = list(obj.get("profit_trades") or [])
    loss = list(obj.get("loss_trades") or [])
    all_rows = profit + loss
    if not all_rows:
        raise SystemExit("no trades found")

    for r in profit:
        r["_is_win"] = 1
    for r in loss:
        r["_is_win"] = 0

    rows = all_rows
    total = len(rows)
    total_win = len(profit)

    # 1) 盈利 vs 亏损 因子分布
    factor_dist = []
    for f in NUM_FACTORS:
        w = np.asarray([_to_float(r.get(f, 0.0)) for r in profit], dtype=np.float64)
        l = np.asarray([_to_float(r.get(f, 0.0)) for r in loss], dtype=np.float64)
        w_mean = float(np.mean(w)) if len(w) else 0.0
        l_mean = float(np.mean(l)) if len(l) else 0.0
        lift = _safe_div(w_mean - l_mean, abs(l_mean) if abs(l_mean) > 1e-12 else 1.0)
        factor_dist.append(
            {
                "factor": f,
                "win_mean": w_mean,
                "loss_mean": l_mean,
                "delta": w_mean - l_mean,
                "lift_vs_loss_mean": lift,
                "ks": _ks_stat(w, l),
                "win_quantiles": _quantiles(w),
                "loss_quantiles": _quantiles(l),
            }
        )

    factor_dist.sort(key=lambda x: abs(float(x["delta"])), reverse=True)

    # 2) S/A/B 分层对比
    by_tier = {}
    for r in rows:
        t = str(r.get("tier", "") or "UNK").upper()
        g = by_tier.setdefault(t, {"n": 0, "win": 0, "pnl": 0.0})
        g["n"] += 1
        g["win"] += int(r.get("_is_win", 0))
        g["pnl"] += _to_float(r.get("realized_pnl_usd", 0.0))
    tier_rows = []
    for t, g in sorted(by_tier.items(), key=lambda kv: kv[0]):
        n = g["n"]
        tier_rows.append(
            {
                "tier": t,
                "trades": n,
                "trade_share": _safe_div(n, total),
                "win_rate": _safe_div(g["win"], n),
                "avg_pnl_usd": _safe_div(g["pnl"], n),
                "total_pnl_usd": g["pnl"],
            }
        )

    # 3) 顺势/逆势维度对比
    def _group_rows(label_key: str) -> list[dict[str, Any]]:
        grouped = {}
        for r in rows:
            a = str(r.get(label_key, "") or "neutral_or_unknown")
            g = grouped.setdefault(a, {"n": 0, "win": 0, "pnl": 0.0})
            g["n"] += 1
            g["win"] += int(r.get("_is_win", 0))
            g["pnl"] += _to_float(r.get("realized_pnl_usd", 0.0))
        out_rows = []
        for a, g in sorted(grouped.items(), key=lambda kv: kv[0]):
            n = g["n"]
            out_rows.append(
                {
                    label_key: a,
                    "trades": n,
                    "trade_share": _safe_div(n, total),
                    "win_rate": _safe_div(g["win"], n),
                    "avg_pnl_usd": _safe_div(g["pnl"], n),
                    "total_pnl_usd": g["pnl"],
                }
            )
        return out_rows

    align_rows = _group_rows("trend_alignment")
    align_lab_rows = _group_rows("trend_alignment_lab")

    # 4) 单因子分桶（open_adx / open_v_ratio）
    bucket_analysis = {}
    for f in ("open_adx", "open_v_ratio"):
        vals = np.asarray([_to_float(r.get(f, 0.0)) for r in rows], dtype=np.float64)
        qs = np.quantile(vals, [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]).tolist()
        # 防止分位点重复导致空桶
        eps = 1e-12
        for i in range(1, len(qs)):
            if qs[i] <= qs[i - 1]:
                qs[i] = qs[i - 1] + eps
        bins = []
        for i in range(5):
            lo, hi = qs[i], qs[i + 1]
            subset = [r for r in rows if lo <= _to_float(r.get(f, 0.0)) < hi or (i == 4 and _to_float(r.get(f, 0.0)) <= hi)]
            n = len(subset)
            wins = sum(int(r.get("_is_win", 0)) for r in subset)
            pnl = sum(_to_float(r.get("realized_pnl_usd", 0.0)) for r in subset)
            bins.append(
                {
                    "bucket": f"Q{i+1}",
                    "range_lo": lo,
                    "range_hi": hi,
                    "trades": n,
                    "trade_share": _safe_div(n, total),
                    "win_rate": _safe_div(wins, n),
                    "avg_pnl_usd": _safe_div(pnl, n),
                    "total_pnl_usd": pnl,
                    "win_rate_lift_vs_all": _safe_div(_safe_div(wins, n) - _safe_div(total_win, total), _safe_div(total_win, total) if total > 0 else 1.0),
                }
            )
        bucket_analysis[f] = bins

    out = {
        "scope": obj.get("scope") or {},
        "input_file": str(in_path),
        "summary": {
            "profit_trades": len(profit),
            "loss_trades": len(loss),
            "total_trades": total,
            "overall_win_rate": _safe_div(total_win, total),
            "overall_total_pnl_usd": float(sum(_to_float(r.get("realized_pnl_usd", 0.0)) for r in rows)),
        },
        "factor_distribution_win_vs_loss": factor_dist,
        "tier_comparison": tier_rows,
        "trend_alignment_comparison": align_rows,
        "trend_alignment_lab_comparison": align_lab_rows,
        "bucket_analysis": bucket_analysis,
    }

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "eth_factor_analysis_20220426_20260426.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "out": str(out_path)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

