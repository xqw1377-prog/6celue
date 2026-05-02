from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if os.environ.get("V5_DIAGNOSTICS_LOG_DISABLE") is None and os.environ.get("V5_DIAGNOSTICS_LOG_PATH") is None:
    os.environ["V5_DIAGNOSTICS_LOG_DISABLE"] = "1"

from engine.backtest import (  # noqa: E402
    bt_v4,
    calc_metrics,
    filter_signals_post_vpe,
    gen_edge_touch_signals,
    precompute,
    vpe_filter_signals,
)
from run_24_dc_baseline_gate import BASELINE, check_gates  # noqa: E402


LIVE14 = [
    "HYPE",
    "ENA",
    "LINK",
    "AAVE",
    "DOGE",
    "ADA",
    "XMR",
    "SUI",
    "FET",
    "ORDI",
    "SOL",
    "ETH",
    "XRP",
    "LTC",
]


def _utc_stamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _load_json(p: Path) -> dict[str, Any]:
    return json.loads(p.read_text(encoding="utf-8"))


def _write_json(p: Path, data: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _load_data_by_coin(coin: str) -> pl.DataFrame:
    fp = ROOT / "data" / f"{coin.lower()}_futures_3m_4y.parquet"
    if not fp.exists():
        raise FileNotFoundError(fp)
    return pl.read_parquet(fp)


def _years_from_bars(n_bars: int) -> float:
    return float(n_bars) / (365.25 * 24.0 * 20.0)


def _run_metrics(
    *,
    coin: str,
    precomputed: tuple[pl.DataFrame, dict[str, Any]],
    cfg: dict[str, Any],
    edge_threshold: float,
    volume_ratio_max: float,
) -> dict[str, Any] | None:
    cfg2 = json.loads(json.dumps(cfg))
    cfg2.setdefault("signal", {})
    cfg2["signal"]["edge_threshold"] = float(edge_threshold)
    cfg2["signal"]["volume_ratio_max"] = float(volume_ratio_max)
    try:
        sig = cfg2["signal"]
        ex = cfg2.get("exit_rules") or cfg2.get("exit") or {}
        risk_cfg = cfg2.get("risk") or {}

        omega_low = float(sig["omega_range"][0])
        omega_high = float(sig["omega_range"][1])
        edge_thr = float(sig["edge_threshold"])
        use_kf = bool(sig.get("kappa_direction_filter", False))
        use_af = bool(sig.get("adx_filter", False))
        adx_threshold = float(sig.get("adx_threshold", 25.0) or 25.0)
        vol_max = float(sig["volume_ratio_max"])

        post_omega_mode = str(os.environ.get("VPE_POST_OMEGA_MODE", "range") or "range").strip().lower()
        post_omega_low_mult = float(os.environ.get("VPE_POST_OMEGA_LOW_MULT", "1.0") or 1.0)
        post_omega_high_mult = float(os.environ.get("VPE_POST_OMEGA_HIGH_MULT", "1.0") or 1.0)
        if post_omega_mode in {"range", "on", "full"}:
            post_omega_low = omega_low * post_omega_low_mult
            post_omega_high = omega_high * post_omega_high_mult
        elif post_omega_mode in {"low", "low_only", "lowonly"}:
            post_omega_low = omega_low * post_omega_low_mult
            post_omega_high = 900.0
        else:
            post_omega_low = -1.0
            post_omega_high = 900.0

        post_vol_disable = str(os.environ.get("VPE_POST_VOL_DISABLE", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
        post_vol_mult = float(os.environ.get("VPE_POST_VOL_MULT", "1.0") or 1.0)
        post_vol_override = os.environ.get("VPE_POST_VOL_MAX")
        if post_vol_disable:
            post_vol_max = 1e9
        elif post_vol_override is not None and str(post_vol_override).strip() != "":
            post_vol_max = float(post_vol_override)
        else:
            post_vol_max = vol_max * post_vol_mult

        atr_sl = float(ex.get("atr_sl_multiplier", ex.get("atr_sl")) or 0.0)
        atr_period = int(ex.get("atr_period", 60) or 60)
        trail = float(ex.get("trailing_step") or 0.0)
        max_rr = float(ex.get("max_rr") or 0.0)
        cooldown = int(ex.get("cooldown_bars") or 0)
        confirm = int(ex.get("confirm_bars", 1) or 1)
        max_hold = int(ex.get("max_hold_bars") or 0)
        risk_pct = float(ex.get("risk_pct", risk_cfg.get("risk_pct", 0.05)) or 0.05)
        cost_per_side = float((cfg2.get("cost_model") or {}).get("total_per_side", 0.0006) or 0.0006)

        df, ind = precomputed
        years = float(len(df)) / (365.25 * 24.0 * 20.0)

        prev_env: dict[str, str | None] = {}
        for k, v in (cfg2.get("vpe_profile") or {}).items():
            prev_env[k] = os.environ.get(k)
            os.environ[k] = str(v)
        for k, v in (cfg2.get("offline_env") or {}).items():
            if k not in prev_env:
                prev_env[k] = os.environ.get(k)
            os.environ[k] = str(v)
        try:
            sig_r, sig_s = gen_edge_touch_signals(ind["h_max_4h"], ind["l_min_4h"], ind["c"], edge_thr)
            sig_r, sig_s, _vpe_diag = vpe_filter_signals(
                ind["o"], ind["h"], ind["lo"], ind["c"], ind["v"], ind["regime_state"], sig_r, sig_s
            )
            sig_r, sig_s = filter_signals_post_vpe(
                sig_r, sig_s,
                ind["omega"], ind["is_event"], ind["vol_ratio"], ind["kappa_mom5"], ind["adx"], ind["pdi"], ind["mdi"],
                post_omega_low, post_omega_high, post_vol_max, use_kf, use_af, adx_threshold,
            )
            prs = bt_v4(
                ind["h"],
                ind["lo"],
                ind["c"],
                ind["o"],
                sig_r,
                sig_s,
                atr_sl,
                atr_period,
                trail,
                max_rr,
                cooldown,
                confirm,
                max_hold,
                cost_per_side,
            )
        finally:
            for k, old in prev_env.items():
                if old is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = old

        m = calc_metrics(prs, years, risk_pct)
        if not isinstance(m, dict) or not m:
            return None
        m["coin"] = coin
        m["edge_threshold"] = float(edge_threshold)
        m["volume_ratio_max"] = float(volume_ratio_max)
        return m
    except Exception:
        return None


def _score_candidate(*, ok: bool, fails: list[str], m: dict[str, Any], base_edge: float, base_vol: float) -> tuple:
    wr = float(m.get("wr", 0.0) or 0.0) * 100.0
    pf = float(m.get("pf", 0.0) or 0.0)
    ann = float(m.get("ann_pct", 0.0) or 0.0)
    dd = float(m.get("dd_pct", 0.0) or 0.0)
    rdd = float(m.get("r_dd", 0.0) or 0.0)
    max_cl = int(m.get("max_cl", 999) or 999)

    edge = float(m.get("edge_threshold", 0.0) or 0.0)
    vol = float(m.get("volume_ratio_max", 0.0) or 0.0)
    n_changed = int(abs(edge - base_edge) > 1e-12) + int(abs(vol - base_vol) > 1e-12)
    delta = abs(edge - base_edge) + abs(vol - base_vol) * 0.05

    fail_pen = len(fails)
    return (
        0 if ok else 1,
        fail_pen,
        n_changed,
        delta,
        -wr,
        -pf,
        -ann,
        dd,
        max_cl,
        -rdd,
    )


def _build_candidate_file(
    *,
    coin: str,
    base_name: str,
    cfg: dict[str, Any],
    m: dict[str, Any],
    ok: bool,
    fails: list[str],
    out_path: Path,
) -> None:
    sig = dict(cfg.get("signal") or {})
    sig["edge_threshold"] = float(m.get("edge_threshold", sig.get("edge_threshold", 0.0)) or 0.0)
    sig["volume_ratio_max"] = float(m.get("volume_ratio_max", sig.get("volume_ratio_max", 0.0)) or 0.0)

    ex = dict(cfg.get("exit_rules") or {})
    cost_model = dict(cfg.get("cost_model") or {})

    wr_pct = round(float(m.get("wr", 0.0) or 0.0) * 100.0, 2)
    pf = round(float(m.get("pf", 0.0) or 0.0), 2)
    dd_pct = round(float(m.get("dd_pct", 0.0) or 0.0), 1)
    ann_pct = round(float(m.get("ann_pct", 0.0) or 0.0), 1)
    r_dd = round(float(m.get("r_dd", 0.0) or 0.0), 1)
    max_cl = int(m.get("max_cl", 0) or 0)

    sid = f"{coin.lower()}02_candidate_autosweep_{out_path.stem}"
    payload = {
        "strategy_id": sid,
        "display_name": f"{coin}02 Candidate AutoSweep {out_path.stem}",
        "version": int(cfg.get("version", 5) or 5),
        "status": "candidate_autosweep",
        "description": f"{coin}02 autosweep candidate. Signal-only micro grid on edge_threshold and volume_ratio_max.",
        "lineage": {
            "base": base_name,
            "optimization_method": "Signal-only micro grid on edge_threshold + volume_ratio_max (keep exit_rules unchanged).",
            "selected_metrics": {
                "wr_pct": wr_pct,
                "pf": pf,
                "max_cl": max_cl,
                "dd_pct": dd_pct,
                "ann_pct": ann_pct,
                "r_dd": r_dd,
                "n_trades": int(m.get("n_trades", 0) or 0),
            },
            "gate_result": {
                "ok": bool(ok),
                "fails": list(fails or []),
            },
        },
        "cost_model": cost_model,
        "signal": sig,
        "exit_rules": ex,
        "backtest_metrics_rmultiple": dict(cfg.get("backtest_metrics_rmultiple") or {}),
    }
    _write_json(out_path, payload)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--coins", default=",".join(LIVE14))
    ap.add_argument("--edge-step", type=float, default=0.0001)
    ap.add_argument("--edge-steps", type=int, default=2)
    ap.add_argument("--vol-step", type=float, default=0.05)
    ap.add_argument("--vol-steps", type=int, default=1)
    ap.add_argument("--out-dir", default="outputs/live14_candidate_sweep")
    ap.add_argument("--write-candidates", action="store_true")
    args = ap.parse_args()

    coins = [c.strip().upper() for c in str(args.coins or "").split(",") if c.strip()]
    if not coins:
        coins = list(LIVE14)

    import numpy as np
    d = np.ones(600, dtype=np.float64)
    di = np.arange(10, dtype=np.int64)
    _ = bt_v4(d, d, d, d, di, di, 1.0, 2, 0.5, 8.0, 5, 0, 480, 0.0006)

    stamp = _utc_stamp()
    out_dir = (ROOT / str(args.out_dir)).resolve()
    run_out = out_dir / f"run_{stamp}.json"
    per_coin_out = out_dir / f"per_coin_{stamp}"
    per_coin_out.mkdir(parents=True, exist_ok=True)

    summary: dict[str, Any] = {
        "meta": {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "coins": coins,
            "edge_step": float(args.edge_step),
            "edge_steps": int(args.edge_steps),
            "vol_step": float(args.vol_step),
            "vol_steps": int(args.vol_steps),
        },
        "results": [],
    }

    candidates_dir = (ROOT / "config" / "strategies_candidates").resolve()

    total = len(coins)
    for idx, coin in enumerate(coins, start=1):
        print(f"[{idx}/{total}] {coin} ...", flush=True)
        b = BASELINE.get(coin)
        if not b:
            summary["results"].append({"coin": coin, "error": "no_baseline"})
            continue

        cfg_path = (ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json").resolve()
        if not cfg_path.exists():
            summary["results"].append({"coin": coin, "error": f"missing_config:{cfg_path}"})
            continue

        cfg = _load_json(cfg_path)
        sig0 = cfg.get("signal") or {}
        base_edge = float(sig0.get("edge_threshold", 0.0) or 0.0)
        base_vol = float(sig0.get("volume_ratio_max", 0.0) or 0.0)

        df = _load_data_by_coin(coin)
        ind = precompute(df)
        precomp = (df, ind)

        base_m = _run_metrics(coin=coin, precomputed=precomp, cfg=cfg, edge_threshold=base_edge, volume_ratio_max=base_vol)
        if base_m is None:
            summary["results"].append({"coin": coin, "error": "metrics_failed"})
            continue

        base_ok, base_fails = check_gates(coin, base_m, b)
        if base_ok:
            print("  base: PASS", flush=True)
        else:
            print(f"  base: FAIL ({len(base_fails)})", flush=True)

        best = {
            "ok": bool(base_ok),
            "fails": list(base_fails),
            "metrics": base_m,
            "score": _score_candidate(ok=bool(base_ok), fails=list(base_fails), m=base_m, base_edge=base_edge, base_vol=base_vol),
        }

        if not base_ok:
            edge_vals = []
            for k in range(-int(args.edge_steps), int(args.edge_steps) + 1):
                v = base_edge + float(k) * float(args.edge_step)
                if v > 0:
                    edge_vals.append(round(v, 7))
            edge_vals = sorted(set(edge_vals))

            vol_vals = []
            for k in range(-int(args.vol_steps), int(args.vol_steps) + 1):
                v = base_vol + float(k) * float(args.vol_step)
                v = min(1.0, max(0.05, v))
                vol_vals.append(round(v, 3))
            vol_vals = sorted(set(vol_vals))

            for edge in edge_vals:
                for vol in vol_vals:
                    m = _run_metrics(coin=coin, precomputed=precomp, cfg=cfg, edge_threshold=edge, volume_ratio_max=vol)
                    if m is None:
                        continue
                    ok, fails = check_gates(coin, m, b)
                    score = _score_candidate(ok=bool(ok), fails=list(fails), m=m, base_edge=base_edge, base_vol=base_vol)
                    if score < best["score"]:
                        best = {"ok": bool(ok), "fails": list(fails), "metrics": m, "score": score}

        out_item = {
            "coin": coin,
            "tier": b.get("tier"),
            "baseline": b,
            "base": {
                "edge_threshold": base_edge,
                "volume_ratio_max": base_vol,
                "ok": bool(base_ok),
                "fails": list(base_fails),
            },
            "best": {
                "edge_threshold": float(best["metrics"].get("edge_threshold", 0.0) or 0.0),
                "volume_ratio_max": float(best["metrics"].get("volume_ratio_max", 0.0) or 0.0),
                "ok": bool(best["ok"]),
                "fails": list(best["fails"]),
                "actual": {
                    "wr_pct": round(float(best["metrics"].get("wr", 0.0) or 0.0) * 100.0, 2),
                    "pf": float(best["metrics"].get("pf", 0.0) or 0.0),
                    "max_cl": int(best["metrics"].get("max_cl", 0) or 0),
                    "dd_pct": float(best["metrics"].get("dd_pct", 0.0) or 0.0),
                    "ann_pct": float(best["metrics"].get("ann_pct", 0.0) or 0.0),
                    "r_dd": float(best["metrics"].get("r_dd", 0.0) or 0.0),
                    "n_trades": int(best["metrics"].get("n_trades", 0) or 0),
                },
            },
        }
        summary["results"].append(out_item)
        _write_json(per_coin_out / f"{coin}.json", out_item)
        _write_json(run_out, summary)

        if bool(args.write_candidates):
            if out_item["best"]["ok"] and (not out_item["base"]["ok"]):
                fname = f"{coin.lower()}02_candidate_autosweep_{stamp}.json"
                out_path = candidates_dir / fname
                _build_candidate_file(
                    coin=coin,
                    base_name=f"{coin.lower()}02_golden",
                    cfg=cfg,
                    m=best["metrics"],
                    ok=bool(best["ok"]),
                    fails=list(best["fails"]),
                    out_path=out_path,
                )
                print(f"  candidate_written: {out_path.name}", flush=True)
        print(f"  best: {'PASS' if out_item['best']['ok'] else 'FAIL'} edge={out_item['best']['edge_threshold']} vol={out_item['best']['volume_ratio_max']}", flush=True)

    _write_json(run_out, summary)
    ok_count = sum(1 for r in summary["results"] if isinstance(r, dict) and (r.get("best") or {}).get("ok"))
    print(json.dumps({"ok": True, "out": str(run_out), "best_ok": ok_count, "coins": len(coins)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
