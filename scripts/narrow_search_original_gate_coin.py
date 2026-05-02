import argparse
import copy
import json
import random
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5

ORIG = {
    "HYPE": {"wr": 79.30, "pf": 12.46, "cl": 3, "dd": 5.1, "ann": 680.5, "r_dd": 132.2},
    "ENA": {"wr": 73.99, "pf": 17.32, "cl": 4, "dd": 5.2, "ann": 632.4, "r_dd": 120.3},
    "NEAR": {"wr": 76.01, "pf": 13.49, "cl": 4, "dd": 5.2, "ann": 418.3, "r_dd": 80.6},
    "TAO": {"wr": 78.29, "pf": 11.56, "cl": 4, "dd": 6.3, "ann": 625.7, "r_dd": 99.5},
    "LINK": {"wr": 76.65, "pf": 12.40, "cl": 4, "dd": 6.8, "ann": 346.7, "r_dd": 51.2},
    "AAVE": {"wr": 76.53, "pf": 10.68, "cl": 5, "dd": 5.7, "ann": 384.5, "r_dd": 67.3},
    "DOGE": {"wr": 77.00, "pf": 11.28, "cl": 4, "dd": 5.3, "ann": 207.6, "r_dd": 39.0},
    "ADA": {"wr": 76.17, "pf": 10.21, "cl": 3, "dd": 5.2, "ann": 200.4, "r_dd": 38.7},
    "XMR": {"wr": 77.62, "pf": 9.31, "cl": 4, "dd": 6.8, "ann": 390.9, "r_dd": 57.3},
    "SUI": {"wr": 75.81, "pf": 10.92, "cl": 4, "dd": 8.5, "ann": 303.5, "r_dd": 35.7},
    "FET": {"wr": 78.08, "pf": 8.74, "cl": 4, "dd": 6.8, "ann": 397.6, "r_dd": 58.3},
    "ORDI": {"wr": 79.30, "pf": 8.74, "cl": 4, "dd": 10.0, "ann": 427.8, "r_dd": 42.7},
    "SOL": {"wr": 77.31, "pf": 9.61, "cl": 3, "dd": 5.2, "ann": 111.8, "r_dd": 21.6},
    "ETH": {"wr": 76.43, "pf": 10.11, "cl": 3, "dd": 5.2, "ann": 83.5, "r_dd": 16.1},
    "XRP": {"wr": 77.20, "pf": 8.33, "cl": 4, "dd": 6.5, "ann": 246.6, "r_dd": 37.8},
    "LTC": {"wr": 80.11, "pf": 7.04, "cl": 3, "dd": 5.1, "ann": 200.2, "r_dd": 39.5},
    "AVAX": {"wr": 77.66, "pf": 7.59, "cl": 4, "dd": 9.4, "ann": 317.8, "r_dd": 33.7},
    "WLD": {"wr": 76.73, "pf": 8.14, "cl": 5, "dd": 8.2, "ann": 291.4, "r_dd": 35.5},
    "BNB": {"wr": 75.70, "pf": 6.08, "cl": 4, "dd": 6.7, "ann": 291.9, "r_dd": 43.8},
    "OP": {"wr": 79.60, "pf": 5.20, "cl": 4, "dd": 10.0, "ann": 480.0, "r_dd": 48.0},
    "TIA": {"wr": 80.00, "pf": 5.97, "cl": 5, "dd": 9.2, "ann": 437.4, "r_dd": 47.3},
    "RENDER": {"wr": 78.00, "pf": 5.28, "cl": 4, "dd": 6.5, "ann": 235.1, "r_dd": 36.0},
    "BTC": {"wr": 75.71, "pf": 5.18, "cl": 3, "dd": 7.4, "ann": 144.6, "r_dd": 19.6},
    "BCH": {"wr": 75.38, "pf": 5.46, "cl": 5, "dd": 9.0, "ann": 257.9, "r_dd": 28.6},
}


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


def _load_df_upto(coin: str, max_ts_ms: int) -> pl.DataFrame:
    p = ROOT / "data" / run_v5.COIN_MAP[coin][1]
    if max_ts_ms <= 0:
        return pl.read_parquet(p)
    return (
        pl.scan_parquet(p)
        .filter(pl.col("timestamp") <= int(max_ts_ms))
        .collect()
    )


def _check_original_gate(coin: str, m: dict[str, Any]) -> tuple[bool, list[str]]:
    b = ORIG[coin]
    wr = float(m.get("wr", 0.0)) * 100.0
    pf = float(m.get("pf", 0.0))
    cl = int(m.get("max_cl", 99) or 99)
    dd = float(m.get("dd_pct", 999.0))
    ann = float(m.get("ann_pct", 0.0))
    rdd = float(m.get("r_dd", 0.0))
    fails: list[str] = []
    if wr + 1e-9 < float(b["wr"]):
        fails.append("WR")
    if pf + 1e-9 < float(b["pf"]):
        fails.append("PF")
    if cl > int(b["cl"]):
        fails.append("CL")
    if dd - 1e-9 > float(b["dd"]):
        fails.append("DD")
    if ann + 1e-9 < float(b["ann"]):
        fails.append("ANN")
    if rdd + 1e-9 < float(b["r_dd"]):
        fails.append("RDD")
    return (len(fails) == 0), fails


def _score_margins(coin: str, m: dict[str, Any]) -> tuple[int, float]:
    b = ORIG[coin]
    wr = float(m.get("wr", 0.0)) * 100.0
    pf = float(m.get("pf", 0.0))
    cl = int(m.get("max_cl", 99) or 99)
    dd = float(m.get("dd_pct", 999.0))
    ann = float(m.get("ann_pct", 0.0))
    rdd = float(m.get("r_dd", 0.0))
    margins = [
        wr - float(b["wr"]),
        pf - float(b["pf"]),
        float(b["cl"]) - float(cl),
        float(b["dd"]) - float(dd),
        ann - float(b["ann"]),
        rdd - float(b["r_dd"]),
    ]
    fails = sum(1 for x in margins if x < -1e-9)
    return fails, float(sum(margins))


@dataclass
class Candidate:
    cfg: dict
    metrics: dict
    fails: list[str]
    fails_n: int
    margin_sum: float


def _apply_variant(base_cfg: dict, rng: random.Random) -> dict:
    cfg = copy.deepcopy(base_cfg)
    sig = cfg.get("signal") or {}
    ex = cfg.get("exit_rules") or cfg.get("exit") or {}
    cfg["signal"] = sig
    cfg["exit_rules"] = ex

    def _jitter(v: float, *, pct: float, mn: float | None = None, mx: float | None = None) -> float:
        out = float(v) * (1.0 + rng.uniform(-pct, pct))
        if mn is not None:
            out = max(float(mn), out)
        if mx is not None:
            out = min(float(mx), out)
        return out

    if "edge_threshold" in sig:
        if rng.random() < 0.75:
            sig["edge_threshold"] = _jitter(float(sig["edge_threshold"]), pct=0.35, mn=0.001)
        else:
            sig["edge_threshold"] = float(sig["edge_threshold"]) * rng.choice([0.85, 0.95, 1.05, 1.15, 1.25])

    if "volume_ratio_max" in sig:
        sig["volume_ratio_max"] = _jitter(float(sig["volume_ratio_max"]), pct=0.35, mn=0.05, mx=5.0)

    if "omega_range" in sig and isinstance(sig.get("omega_range"), (list, tuple)) and len(sig["omega_range"]) >= 2:
        lo = float(sig["omega_range"][0])
        hi = float(sig["omega_range"][1])
        if rng.random() < 0.65:
            lo = _jitter(lo, pct=0.30, mn=0.05)
            hi = _jitter(hi, pct=0.20, mn=lo + 0.05)
        else:
            lo = lo * rng.choice([0.85, 0.95, 1.05, 1.15])
            hi = hi * rng.choice([0.90, 1.00, 1.10])
            if hi <= lo + 0.05:
                hi = lo + 0.05
        sig["omega_range"] = [float(lo), float(hi)]

    if "atr_sl_multiplier" in ex:
        ex["atr_sl_multiplier"] = _jitter(float(ex["atr_sl_multiplier"]), pct=0.30, mn=0.5, mx=30.0)
    elif "atr_sl" in ex:
        ex["atr_sl"] = _jitter(float(ex["atr_sl"]), pct=0.30, mn=0.5, mx=30.0)

    if "trailing_step" in ex:
        ex["trailing_step"] = _jitter(float(ex["trailing_step"]), pct=0.30, mn=0.01, mx=5.0)

    if "max_rr" in ex:
        ex["max_rr"] = _jitter(float(ex["max_rr"]), pct=0.40, mn=0.5, mx=50.0)

    if "confirm_bars" in ex:
        base = int(ex.get("confirm_bars", 1) or 1)
        ex["confirm_bars"] = int(max(1, min(10, base + rng.choice([-2, -1, 0, 0, 1, 2]))))

    if "cooldown_bars" in ex:
        base = int(ex.get("cooldown_bars", 0) or 0)
        ex["cooldown_bars"] = int(max(0, min(4000, base + rng.choice([-10, -5, -2, 0, 0, 2, 5, 10]))))

    if "max_hold_bars" in ex:
        base = int(ex.get("max_hold_bars", 1) or 1)
        ex["max_hold_bars"] = int(max(60, min(10000, int(round(base * rng.choice([0.60, 0.75, 0.90, 1.00, 1.15, 1.35, 1.60]))))))

    return cfg


def main() -> None:
    ap = argparse.ArgumentParser(description="Narrow randomized search to satisfy ORIGINAL gate for one coin (engine=v5)")
    ap.add_argument("--coin", type=str, required=True)
    ap.add_argument("--trials", type=int, default=400)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--cutoff-baseline-json", type=str, default="docs/baselines/all24_baseline_20260427_175341.json")
    ap.add_argument("--out", type=str, default="", help="Write report json path (optional)")
    args = ap.parse_args()

    coin = str(args.coin).strip().upper()
    if coin not in ORIG:
        raise SystemExit(f"Unknown coin baseline: {coin}")
    if coin not in run_v5.COIN_MAP:
        raise SystemExit(f"Unknown coin in COIN_MAP: {coin}")

    cutoff_path = Path(str(args.cutoff_baseline_json)).resolve()
    cutoffs = _load_cutoffs(cutoff_path)
    mx = int(cutoffs.get(coin, 0) or 0)
    if mx <= 0:
        raise SystemExit(f"No cutoff for coin={coin} in baseline json: {cutoff_path}")

    df = _load_df_upto(coin, mx)
    ind = run_v5.precompute(df)
    precomputed = (df, ind)

    base_cfg = run_v5.load_config(coin)
    base_m = run_v5.run_coin(coin, verbose=False, cfg=base_cfg, precomputed=precomputed) or {}
    base_ok, base_fails = _check_original_gate(coin, base_m)
    base_fails_n, base_margin_sum = _score_margins(coin, base_m)

    rng = random.Random(int(args.seed))
    best: Candidate | None = None
    passed: list[dict] = []
    trace: list[dict] = []

    t0 = time.time()
    for i in range(int(args.trials)):
        cfg = _apply_variant(base_cfg, rng)
        m = run_v5.run_coin(coin, verbose=False, cfg=cfg, precomputed=precomputed) or {}
        ok, fails = _check_original_gate(coin, m)
        fails_n, margin_sum = _score_margins(coin, m)
        cand = Candidate(cfg=cfg, metrics=m, fails=fails, fails_n=fails_n, margin_sum=margin_sum)
        if best is None or (cand.fails_n, -cand.margin_sum) < (best.fails_n, -best.margin_sum):
            best = cand
        if ok:
            passed.append(
                {
                    "metrics": {
                        "wr_pct": round(float(m.get("wr", 0.0)) * 100.0, 2),
                        "pf": round(float(m.get("pf", 0.0)), 4),
                        "max_cl": int(m.get("max_cl", 0) or 0),
                        "dd_pct": round(float(m.get("dd_pct", 0.0)), 4),
                        "ann_pct": round(float(m.get("ann_pct", 0.0)), 4),
                        "r_dd": round(float(m.get("r_dd", 0.0)), 4),
                        "n_trades": int(m.get("n_trades", 0) or 0),
                    },
                    "cfg_patch": {
                        "signal": cfg.get("signal") or {},
                        "exit_rules": cfg.get("exit_rules") or cfg.get("exit") or {},
                    },
                }
            )
            if len(passed) >= 4:
                break
        if i < 10:
            trace.append({"i": i, "ok": ok, "fails": fails})

    elapsed = time.time() - t0
    best = best or Candidate(cfg=base_cfg, metrics=base_m, fails=base_fails, fails_n=base_fails_n, margin_sum=base_margin_sum)
    report = {
        "coin": coin,
        "cutoff_baseline": str(cutoff_path.as_posix()),
        "cutoff_max_ts_ms": int(mx),
        "trials": int(args.trials),
        "seed": int(args.seed),
        "elapsed_sec": round(float(elapsed), 3),
        "orig": ORIG[coin],
        "base": {
            "ok": bool(base_ok),
            "fails": base_fails,
            "metrics": {
                "wr_pct": round(float(base_m.get("wr", 0.0)) * 100.0, 2),
                "pf": round(float(base_m.get("pf", 0.0)), 4),
                "max_cl": int(base_m.get("max_cl", 0) or 0),
                "dd_pct": round(float(base_m.get("dd_pct", 0.0)), 4),
                "ann_pct": round(float(base_m.get("ann_pct", 0.0)), 4),
                "r_dd": round(float(base_m.get("r_dd", 0.0)), 4),
                "n_trades": int(base_m.get("n_trades", 0) or 0),
            },
        },
        "best": {
            "fails_n": int(best.fails_n),
            "margin_sum": round(float(best.margin_sum), 6),
            "fails": best.fails,
            "metrics": {
                "wr_pct": round(float(best.metrics.get("wr", 0.0)) * 100.0, 2),
                "pf": round(float(best.metrics.get("pf", 0.0)), 4),
                "max_cl": int(best.metrics.get("max_cl", 0) or 0),
                "dd_pct": round(float(best.metrics.get("dd_pct", 0.0)), 4),
                "ann_pct": round(float(best.metrics.get("ann_pct", 0.0)), 4),
                "r_dd": round(float(best.metrics.get("r_dd", 0.0)), 4),
                "n_trades": int(best.metrics.get("n_trades", 0) or 0),
            },
            "cfg_patch": {
                "signal": best.cfg.get("signal") or {},
                "exit_rules": best.cfg.get("exit_rules") or best.cfg.get("exit") or {},
            },
        },
        "passed_count": len(passed),
        "passed": passed[:4],
        "trace": trace,
    }

    out_path = Path(
        str(args.out).strip()
        or f"docs/baselines/orig_search_{coin}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    )
    out_path = (ROOT / out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}", flush=True)
    print(json.dumps({"coin": coin, "base_ok": base_ok, "passed": len(passed), "best_fails": best.fails[:6]}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()

