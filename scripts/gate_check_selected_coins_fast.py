import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5
from run_24_dc_baseline_gate import BASELINE, evaluate_gates_two_layer, tier_rank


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


def _truncate_df(df: pl.DataFrame, max_ts_ms: int) -> pl.DataFrame:
    return df.filter(pl.col("timestamp") <= int(max_ts_ms)) if max_ts_ms else df


def main() -> None:
    ap = argparse.ArgumentParser(description="Fast frozen gate check for selected coins")
    ap.add_argument("--coins", type=str, required=True, help="Comma-separated coins, e.g. RENDER,LINK,ORDI")
    ap.add_argument(
        "--cutoff-baseline-json",
        type=str,
        default="docs/baselines/run24_baseline_20260424_014733.json",
    )
    ap.add_argument("--eps-rdd", type=float, default=0.1, help="Tiny tolerance for R/DD floor check")
    ap.add_argument("--eps-wr", type=float, default=0.0, help="Tolerance for WR%% floor check")
    ap.add_argument("--eps-pf", type=float, default=0.0, help="Tolerance for PF floor check")
    ap.add_argument("--eps-ann", type=float, default=0.0, help="Tolerance for annualized return floor check")
    ap.add_argument("--out", type=str, default="", help="Write json path (optional)")
    args = ap.parse_args()

    cutoff_path = Path(str(args.cutoff_baseline_json)).resolve()
    if not cutoff_path.exists():
        raise FileNotFoundError(f"cutoff baseline json not found: {cutoff_path}")
    cutoffs = _load_cutoffs(cutoff_path)

    coins = [c.strip().upper() for c in str(args.coins).split(",") if c.strip()]
    coins = [c for c in coins if c in BASELINE and c in run_v5.COIN_MAP]
    if not coins:
        raise SystemExit("No valid coins selected.")

    rows: list[dict] = []
    for coin in coins:
        b = BASELINE[coin]
        mx = int(cutoffs.get(coin, 0) or 0)
        if mx <= 0:
            rows.append({"coin": coin, "tier": b["tier"], "tier_rank": tier_rank(b["tier"]), "ok": False, "fails": ["NO_CUTOFF"]})
            continue
        df_all = pl.read_parquet(ROOT / "data" / run_v5.COIN_MAP[coin][1])
        df = _truncate_df(df_all, mx)
        m = run_v5.run_coin(coin, verbose=False, precomputed=(df, run_v5.precompute(df)))
        if not m:
            rows.append({"coin": coin, "tier": b["tier"], "tier_rank": tier_rank(b["tier"]), "ok": False, "fails": ["NO_RESULT"]})
            continue
        ev = evaluate_gates_two_layer(
            coin,
            m,
            b,
            eps_profit={
                "wr": float(args.eps_wr),
                "pf": float(args.eps_pf),
                "ann": float(args.eps_ann),
                "r_dd": float(args.eps_rdd),
            },
        )
        fails = list(ev["rigorous_fails"]) + list(ev["profit_fails"])
        rows.append(
            {
                "coin": coin,
                "tier": b["tier"],
                "tier_rank": tier_rank(b["tier"]),
                "ok": bool(ev["ok"]),
                "rigorous_ok": bool(ev["rigorous_ok"]),
                "profit_ok": bool(ev["profit_ok"]),
                "fails": fails,
                "rigorous_fails": ev["rigorous_fails"],
                "profit_fails": ev["profit_fails"],
                "near_miss": ev["near_miss"],
                "eps_profit": ev["eps_profit"],
            }
        )

    rows_sorted = sorted(rows, key=lambda x: (x.get("tier_rank", 9), x.get("coin", "")))
    n_ok = sum(1 for r in rows_sorted if r.get("ok"))
    n_rigorous_ok = sum(1 for r in rows_sorted if r.get("rigorous_ok", False))
    n_profit_ok = sum(1 for r in rows_sorted if r.get("profit_ok", False))
    out = {
        "cutoff_baseline": str(cutoff_path.as_posix()),
        "summary": {"ok": n_ok, "rigorous_ok": n_rigorous_ok, "profit_ok": n_profit_ok, "total": len(rows_sorted)},
        "eps_profit": {
            "wr": float(args.eps_wr),
            "pf": float(args.eps_pf),
            "ann": float(args.eps_ann),
            "r_dd": float(args.eps_rdd),
        },
        "rows": rows_sorted,
    }
    out_path = Path(str(args.out).strip() or f"docs/baselines/gate_selected_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json")
    out_path = (ROOT / out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}", flush=True)
    print(json.dumps(out["summary"], ensure_ascii=False), flush=True)
    for r in rows_sorted:
        coin = r.get("coin")
        ok = bool(r.get("ok"))
        fails = r.get("fails") or []
        if ok:
            near = r.get("near_miss") or []
            if near:
                print(f"{coin}: OK (near-miss tolerated: {near[0]})", flush=True)
            else:
                print(f"{coin}: OK", flush=True)
        else:
            head = "; ".join([str(x) for x in fails[:4]])
            more = "" if len(fails) <= 4 else f" (+{len(fails)-4} more)"
            layer = "RIGOROUS_FAIL" if not r.get("rigorous_ok", True) else "PROFIT_FAIL"
            print(f"{coin}: {layer} | {head}{more}", flush=True)


if __name__ == "__main__":
    main()

