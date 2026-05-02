import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5
from engine.backtest import precompute
from run_24_dc_baseline_gate import BASELINE, check_gates, tier_rank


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
    if not max_ts_ms:
        return df
    return df.filter(pl.col("timestamp") <= int(max_ts_ms))


def main() -> None:
    p = argparse.ArgumentParser(description="Gate current configs vs original table on a frozen data cutoff window")
    p.add_argument(
        "--cutoff-baseline",
        default="docs/baselines/run24_baseline_20260424_014733.json",
        help="Run24 baseline json providing per-coin data_max_utc cutoffs",
    )
    p.add_argument("--coin", nargs="*", help="Subset coins (default: all 24 in original table)")
    p.add_argument("--json", default="", help="Write results JSON path")
    args = p.parse_args()

    cutoff_file = Path(args.cutoff_baseline).resolve()
    if not cutoff_file.exists():
        raise FileNotFoundError(f"cutoff baseline json not found: {cutoff_file}")
    cutoffs = _load_cutoffs(cutoff_file)

    coins = [c.upper() for c in args.coin] if args.coin else sorted(BASELINE.keys())
    coins = [c for c in coins if c in BASELINE and c in run_v5.COIN_MAP]
    if not coins:
        print("No valid coins", file=sys.stderr)
        sys.exit(1)

    if hasattr(run_v5, "jit_warmup"):
        run_v5.jit_warmup()

    rows: list[dict] = []
    for coin in coins:
        b = BASELINE[coin]
        mx = cutoffs.get(coin)
        if not mx:
            rows.append({"coin": coin, "tier": b["tier"], "tier_rank": tier_rank(b["tier"]), "ok": False, "fails": ["NO_CUTOFF"]})
            continue
        df = run_v5.load_data(coin)
        df = _truncate_df(df, mx)
        ind = precompute(df)
        m = run_v5.run_coin(coin, verbose=False, precomputed=(df, ind))
        if not m:
            rows.append({"coin": coin, "tier": b["tier"], "tier_rank": tier_rank(b["tier"]), "ok": False, "fails": ["NO_RESULT"]})
            continue
        ok, fails = check_gates(coin, m, b)
        rows.append(
            {
                "coin": coin,
                "tier": b["tier"],
                "tier_rank": tier_rank(b["tier"]),
                "ok": ok,
                "fails": fails,
                "cutoff_ts_ms": int(mx),
                "actual": {
                    "wr_pct": round(float(m.get("wr", 0.0)) * 100.0, 2),
                    "pf": float(m.get("pf", 0.0)),
                    "max_cl": int(m.get("max_cl", 0)),
                    "dd_pct": float(m.get("dd_pct", 0.0)),
                    "ann_pct": float(m.get("ann_pct", 0.0)),
                    "r_dd": float(m.get("r_dd", 0.0)),
                    "n_trades": int(m.get("n_trades", 0) or 0),
                },
            }
        )

    rows_sorted = sorted(rows, key=lambda x: (x.get("tier_rank", 9), x.get("coin", "")))
    n_ok = sum(1 for r in rows_sorted if r.get("ok"))
    out = {"cutoff_baseline": str(cutoff_file.as_posix()), "summary": {"ok": n_ok, "total": len(rows_sorted)}, "rows": rows_sorted}

    out_path = Path(args.json) if str(args.json).strip() else Path("docs/baselines/gate_vs_original_frozen_latest.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}", flush=True)
    print(f"Summary: {n_ok}/{len(rows_sorted)} OK", flush=True)
    if n_ok != len(rows_sorted):
        sys.exit(2)


if __name__ == "__main__":
    main()

