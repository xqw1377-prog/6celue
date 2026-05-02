import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5
from engine.backtest import precompute
from engine.dynamic_universe import build_daily_top_n_universe


def _parse_date_utc(s: str) -> datetime:
    t = str(s or "").strip()
    if not t:
        raise ValueError("empty date")
    if len(t) == 10 and t[4] == "-" and t[7] == "-":
        return datetime.fromisoformat(t).replace(tzinfo=timezone.utc)
    dt = datetime.fromisoformat(t.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _set_window_env(start_dt_utc: datetime, end_dt_utc: datetime) -> None:
    os.environ["BACKTEST_START_DATE"] = start_dt_utc.strftime("%Y-%m-%d")
    os.environ["BACKTEST_END_DATE"] = end_dt_utc.strftime("%Y-%m-%d")


def _load_precomputed(coins: list[str]) -> dict[str, tuple[pl.DataFrame, dict[str, Any]]]:
    out: dict[str, tuple[pl.DataFrame, dict[str, Any]]] = {}
    for coin in coins:
        c = str(coin).upper().strip()
        if not c or c not in run_v5.COIN_MAP:
            continue
        df = run_v5.load_data(c)
        if len(df) < 500:
            continue
        ind = precompute(df)
        out[c] = (df, ind)
    return out


def _build_universe_selected(precomputed_map: dict[str, tuple[pl.DataFrame, dict[str, Any]]], top_n: int) -> dict[str, set[str]]:
    coin_inputs: dict[str, dict[str, Any]] = {}
    for coin, (df, ind) in precomputed_map.items():
        coin_inputs[coin] = {
            "timestamps_ms": df["timestamp"].to_numpy().astype(np.int64),
            "close": ind["c"],
            "h_max_4h": ind["h_max_4h"],
            "l_min_4h": ind["l_min_4h"],
            "vol_ratio": ind["vol_ratio"],
            "omega": ind["omega"],
            "atr": ind["atr"],
        }
    selected_by_date, _ = build_daily_top_n_universe(coin_inputs, int(top_n))
    return selected_by_date


def _aggregate(results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    rows = list(results.values())
    n_trades = int(sum(int(r.get("n_trades", 0) or 0) for r in rows))
    w = float(sum(float(r.get("wr", 0.0) or 0.0) * float(r.get("n_trades", 0) or 0) for r in rows))
    wr = (w / n_trades * 100.0) if n_trades > 0 else 0.0
    return {
        "coins": len(rows),
        "n_trades": n_trades,
        "wr_pct_weighted": round(float(wr), 2),
        "avg_pf": round(float(sum(float(r.get("pf", 0.0) or 0.0) for r in rows) / len(rows)), 3) if rows else 0.0,
        "avg_dd_pct": round(float(sum(float(r.get("dd_pct", 0.0) or 0.0) for r in rows) / len(rows)), 3) if rows else 0.0,
        "avg_ann_pct": round(float(sum(float(r.get("ann_pct", 0.0) or 0.0) for r in rows) / len(rows)), 2) if rows else 0.0,
        "avg_rdd": round(float(sum(float(r.get("r_dd", 0.0) or 0.0) for r in rows) / len(rows)), 3) if rows else 0.0,
        "avg_max_cl": round(float(sum(float(r.get("max_cl", 0.0) or 0.0) for r in rows) / len(rows)), 3) if rows else 0.0,
    }


def _run(coins: list[str], *, precomputed_map: dict[str, tuple[pl.DataFrame, dict[str, Any]]], selected_by_date: dict[str, set[str]] | None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for coin in coins:
        c = str(coin).upper().strip()
        if c not in precomputed_map:
            continue
        df, ind = precomputed_map[c]
        m = run_v5.run_coin(
            c,
            verbose=False,
            universe_selected_by_date=selected_by_date,
            universe_diag_by_date=None,
            precomputed=(df, ind),
        )
        if m:
            out[c] = m
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="A/B test daily Top-N universe value using offline backtest (engine=v5)")
    ap.add_argument(
        "--coins",
        type=str,
        default="BTC,BCH,HYPE,ENA,NEAR,TAO,LINK,AAVE,DOGE,ADA,XMR,SUI,FET,ORDI,SOL,ETH,XRP,LTC,AVAX,WLD,BNB,OP,TIA,RENDER",
    )
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--end-date", type=str, default="", help="UTC date or datetime, default=now(UTC) date")
    ap.add_argument("--top-n", type=int, default=12)
    ap.add_argument("--out", type=str, default="", help="Write json path (default docs/baselines/universe_ab_*.json)")
    args = ap.parse_args()

    coins = [c.strip().upper() for c in str(args.coins).split(",") if c.strip()]
    coins = [c for c in coins if c in run_v5.COIN_MAP]
    if not coins:
        raise SystemExit("No valid coins")

    if str(args.end_date).strip():
        end_dt = _parse_date_utc(str(args.end_date))
    else:
        now = datetime.now(tz=timezone.utc)
        end_dt = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
    start_dt = end_dt - timedelta(days=int(args.days))
    _set_window_env(start_dt, end_dt)

    t0 = time.time()
    precomputed_map = _load_precomputed(coins)
    eligible = sorted(precomputed_map.keys())

    base_results = _run(eligible, precomputed_map=precomputed_map, selected_by_date=None)
    selected_by_date = _build_universe_selected(precomputed_map, int(args.top_n)) if int(args.top_n) > 0 else {}
    top_results = _run(eligible, precomputed_map=precomputed_map, selected_by_date=selected_by_date if selected_by_date else None)
    elapsed = round(time.time() - t0, 2)

    def _row(m: dict[str, Any]) -> dict[str, Any]:
        return {
            "n_trades": int(m.get("n_trades", 0) or 0),
            "wr_pct": round(float(m.get("wr", 0.0) or 0.0) * 100.0, 2),
            "pf": round(float(m.get("pf", 0.0) or 0.0), 4),
            "dd_pct": round(float(m.get("dd_pct", 0.0) or 0.0), 4),
            "ann_pct": round(float(m.get("ann_pct", 0.0) or 0.0), 2),
            "r_dd": round(float(m.get("r_dd", 0.0) or 0.0), 4),
            "max_cl": int(m.get("max_cl", 0) or 0),
        }

    rows: list[dict[str, Any]] = []
    for c in eligible:
        b = base_results.get(c)
        t = top_results.get(c)
        if not b and not t:
            continue
        rows.append(
            {
                "coin": c,
                "baseline": None if not b else _row(b),
                "top_n": None if not t else _row(t),
            }
        )

    report = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "window": {
            "start_utc": start_dt.isoformat(),
            "end_utc_excl": end_dt.isoformat(),
            "days": int(args.days),
        },
        "coins_requested": coins,
        "coins_eligible": eligible,
        "top_n": int(args.top_n),
        "summary": {
            "baseline": _aggregate(base_results),
            "top_n": _aggregate(top_results),
        },
        "elapsed_sec": float(elapsed),
        "rows": rows,
    }

    stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_path = Path(str(args.out).strip() or f"docs/baselines/universe_ab_{stamp}.json")
    out_path = (ROOT / out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}", flush=True)
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()

