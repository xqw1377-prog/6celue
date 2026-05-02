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
    return df.filter(pl.col("timestamp") <= int(max_ts_ms)) if max_ts_ms else df


def _load_df_upto(parquet_path: Path, max_ts_ms: int) -> pl.DataFrame:
    if max_ts_ms <= 0:
        return pl.read_parquet(parquet_path)
    return pl.scan_parquet(parquet_path).filter(pl.col("timestamp") <= int(max_ts_ms)).collect()


def main() -> None:
    cutoff_path = Path(os.environ.get("CUTOFF_BASELINE_JSON", "") or "docs/baselines/run24_baseline_20260424_014733.json").resolve()
    if not cutoff_path.exists():
        raise FileNotFoundError(f"cutoff baseline json not found: {cutoff_path}")
    cutoffs = _load_cutoffs(cutoff_path)

    coins = sorted(BASELINE.keys())
    coins = [c for c in coins if c in run_v5.COIN_MAP]

    rows: list[dict] = []
    for coin in coins:
        b = BASELINE[coin]
        mx = int(cutoffs.get(coin, 0) or 0)
        if mx <= 0:
            rows.append({"coin": coin, "tier": b["tier"], "tier_rank": tier_rank(b["tier"]), "ok": False, "fails": ["NO_CUTOFF"]})
            continue
        parquet_path = ROOT / "data" / run_v5.COIN_MAP[coin][1]
        df = _load_df_upto(parquet_path, mx)
        m = run_v5.run_coin(coin, verbose=False, precomputed=(df, run_v5.precompute(df)))
        if not m:
            rows.append({"coin": coin, "tier": b["tier"], "tier_rank": tier_rank(b["tier"]), "ok": False, "fails": ["NO_RESULT"]})
            continue
        ok, fails = check_gates(coin, m, b)
        rows.append({"coin": coin, "tier": b["tier"], "tier_rank": tier_rank(b["tier"]), "ok": ok, "fails": fails})

    rows_sorted = sorted(rows, key=lambda x: (x.get("tier_rank", 9), x.get("coin", "")))
    n_ok = sum(1 for r in rows_sorted if r.get("ok"))
    out = {"cutoff_baseline": str(cutoff_path.as_posix()), "summary": {"ok": n_ok, "total": len(rows_sorted)}, "rows": rows_sorted}
    out_path = ROOT / "docs" / "baselines" / "gate_vs_original_frozen_latest.json"
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}", flush=True)
    print(f"Summary: {n_ok}/{len(rows_sorted)} OK", flush=True)
    if n_ok != len(rows_sorted):
        sys.exit(2)


if __name__ == "__main__":
    main()
