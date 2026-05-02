import argparse
import copy
import json
import random
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5
from run_24_dc_baseline_gate import BASELINE, check_gates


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


def _load_df_upto(coin: str, max_ts_ms: int) -> pl.DataFrame:
    p = ROOT / "data" / run_v5.COIN_MAP[coin][1]
    if max_ts_ms <= 0:
        return pl.read_parquet(p)
    return (
        pl.scan_parquet(p)
        .filter(pl.col("timestamp") <= int(max_ts_ms))
        .collect()
    )


def _score_margins(coin: str, m: dict) -> tuple[int, float]:
    b = BASELINE[coin]
    wr_pct = float(m.get("wr", 0.0)) * 100.0
    pf = float(m.get("pf", 0.0))
    cl = int(m.get("max_cl", 99))
    dd = float(m.get("dd_pct", 999.0))
    ann = float(m.get("ann_pct", 0.0))
    rdd = float(m.get("r_dd", 0.0))
    margins = [
        wr_pct - float(b["wr"]),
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
    cfg["exit_rules"] = ex

    def _jitter(v: float, *, pct: float, mn: float | None = None, mx: float | None = None) -> float:
        out = float(v) * (1.0 + rng.uniform(-pct, pct))
        if mn is not None:
            out = max(float(mn), out)
        if mx is not None:
            out = min(float(mx), out)
        return out

    if "edge_threshold" in sig:
        sig["edge_threshold"] = _jitter(float(sig["edge_threshold"]), pct=0.12, mn=0.001)

    if "volume_ratio_max" in sig:
        sig["volume_ratio_max"] = _jitter(float(sig["volume_ratio_max"]), pct=0.20, mn=0.05)

    if "omega_range" in sig and isinstance(sig.get("omega_range"), (list, tuple)) and len(sig["omega_range"]) >= 2:
        lo = float(sig["omega_range"][0])
        hi = float(sig["omega_range"][1])
        lo = _jitter(lo, pct=0.15, mn=0.05)
        hi = _jitter(hi, pct=0.10, mn=lo + 0.05)
        sig["omega_range"] = [float(lo), float(hi)]

    if "atr_sl_multiplier" in ex:
        ex["atr_sl_multiplier"] = _jitter(float(ex["atr_sl_multiplier"]), pct=0.15, mn=0.5, mx=8.0)
    elif "atr_sl" in ex:
        ex["atr_sl"] = _jitter(float(ex["atr_sl"]), pct=0.15, mn=0.5, mx=8.0)

    if "trailing_step" in ex:
        ex["trailing_step"] = _jitter(float(ex["trailing_step"]), pct=0.15, mn=0.01, mx=2.0)

    if "max_rr" in ex:
        ex["max_rr"] = _jitter(float(ex["max_rr"]), pct=0.15, mn=0.5, mx=50.0)

    if "confirm_bars" in ex:
        base = int(ex.get("confirm_bars", 1) or 1)
        ex["confirm_bars"] = int(max(1, min(6, base + rng.choice([-1, 0, 0, 1]))))

    if "cooldown_bars" in ex:
        base = int(ex.get("cooldown_bars", 0) or 0)
        ex["cooldown_bars"] = int(max(0, min(1000, base + rng.choice([-2, -1, 0, 0, 1, 2]))))

    if "max_hold_bars" in ex:
        base = int(ex.get("max_hold_bars", 1) or 1)
        ex["max_hold_bars"] = int(max(60, min(6000, int(round(base * rng.choice([0.85, 0.92, 1.0, 1.08, 1.15]))))))

    return cfg


def main() -> None:
    ap = argparse.ArgumentParser(description="Narrow randomized search to satisfy frozen gate for one coin (engine=v5)")
    ap.add_argument("--coin", type=str, required=True)
    ap.add_argument("--trials", type=int, default=80)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--cutoff-baseline-json", type=str, default="docs/baselines/run24_baseline_20260424_014733.json")
    ap.add_argument("--out", type=str, default="", help="Write report json path (optional)")
    args = ap.parse_args()

    coin = str(args.coin).strip().upper()
    if coin not in BASELINE:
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
    base_ok, base_fails = check_gates(coin, base_m, BASELINE[coin])
    base_fails_n, base_margin_sum = _score_margins(coin, base_m)

    rng = random.Random(int(args.seed))
    best: Candidate | None = None
    passed: list[dict] = []
    trace: list[dict] = []

    t0 = time.time()
    for i in range(int(args.trials)):
        cfg = _apply_variant(base_cfg, rng)
        m = run_v5.run_coin(coin, verbose=False, cfg=cfg, precomputed=precomputed) or {}
        ok, fails = check_gates(coin, m, BASELINE[coin])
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
            if len(passed) >= 6:
                break
        if i < 8:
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
        "passed": passed[:6],
        "trace": trace,
    }

    out_path = Path(str(args.out).strip() or f"docs/baselines/narrow_search_{coin}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json")
    out_path = (ROOT / out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path}", flush=True)
    print(json.dumps({"coin": coin, "base_ok": base_ok, "passed": len(passed), "best_fails": best.fails[:4]}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
