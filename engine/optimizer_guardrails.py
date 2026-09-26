from __future__ import annotations

import copy
import json
import math
import os
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PARAM_KEYS = [
    "omega_low_mult",
    "omega_low_floor",
    "edge_mult",
    "vol_mult",
    "confirm_bars",
]

DRIFT_OUTPUT_DIRNAME = "optimizer_drift"
SURVIVAL_OUTPUT_DIRNAME = "survival_guard"

SURVIVAL_WINDOWS: dict[str, dict[str, float | int | None]] = {
    "180d": {
        "window_days": 180,
        "min_trades": 12,
        "max_dd_pct": 18.0,
        "min_pf": 1.0,
        "min_ann_pct": -5.0,
    },
    "4y": {
        "window_days": None,
        "min_trades": 24,
        "max_dd_pct": 35.0,
        "min_pf": 0.95,
        "min_ann_pct": -2.0,
    },
}


def _utc_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _safe_float(value: Any) -> float | None:
    try:
        if value is None:
            return None
        return float(value)
    except Exception:
        return None


def _param_vector(params: dict[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    for key in PARAM_KEYS:
        value = _safe_float(params.get(key))
        if value is not None:
            out[key] = value
    return out


def iter_summary_rows(summary: dict[str, Any]) -> list[tuple[str, dict[str, Any], dict[str, Any], dict[str, Any]]]:
    by_coin = summary.get("by_coin") if isinstance(summary.get("by_coin"), dict) else {}
    rows: list[tuple[str, dict[str, Any], dict[str, Any], dict[str, Any]]] = []
    for coin, row in by_coin.items():
        if not isinstance(row, dict):
            continue
        best = row.get("best") if isinstance(row.get("best"), dict) else {}
        metrics = best.get("metrics") if isinstance(best.get("metrics"), dict) else {}
        if not best or not metrics:
            continue
        rows.append((str(coin).upper(), row, best, metrics))
    return rows


def load_parameter_history(history_path: Path) -> dict[str, Any]:
    payload = _read_json(history_path)
    entries = payload.get("entries")
    if not isinstance(entries, list):
        payload["entries"] = []
    return payload


def append_parameter_history_from_summary(
    summary_path: Path,
    *,
    state_dir: Path,
) -> dict[str, Any]:
    summary = _read_json(summary_path)
    run_id = str(summary.get("run_id") or summary_path.parent.name or "")
    generated_at_utc = str(summary.get("generated_at_utc") or _utc_iso())
    history_path = state_dir / "parameter_history.json"
    payload = load_parameter_history(history_path)
    entries = payload["entries"]

    existing_keys = {
        (
            str(item.get("run_id") or ""),
            str(item.get("coin") or "").upper(),
        )
        for item in entries
        if isinstance(item, dict)
    }

    appended = 0
    for coin, row, best, metrics in iter_summary_rows(summary):
        key = (run_id, coin)
        if key in existing_keys:
            continue
        entry = {
            "generated_at_utc": generated_at_utc,
            "run_id": run_id,
            "coin": coin,
            "symbol": f"{coin}USDT",
            "scope": "monthly_tuning_30d",
            "summary_path": str(summary_path),
            "candidate_path": str(row.get("candidate_path") or ""),
            "params": _param_vector(best.get("params") if isinstance(best.get("params"), dict) else {}),
            "metrics": {
                "n_trades": int(metrics.get("n_trades", 0) or 0),
                "wr_pct": float(metrics.get("wr_pct", 0.0) or 0.0),
                "pf": float(metrics.get("pf", 0.0) or 0.0),
                "max_cl": int(metrics.get("max_cl", 0) or 0),
                "dd_pct": float(metrics.get("dd_pct", 0.0) or 0.0),
                "ann_pct": float(metrics.get("ann_pct", 0.0) or 0.0),
            },
        }
        entries.append(entry)
        existing_keys.add(key)
        appended += 1

    entries.sort(key=lambda item: (str(item.get("coin") or ""), str(item.get("generated_at_utc") or "")))
    payload["updated_at_utc"] = _utc_iso()
    payload["entries"] = entries
    payload["last_summary_path"] = str(summary_path)
    payload["last_run_id"] = run_id
    _write_json(history_path, payload)
    return {
        "ok": True,
        "history_path": str(history_path),
        "entries_total": len(entries),
        "entries_appended": appended,
        "run_id": run_id,
    }


def _calc_param_stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {
            "count": 0,
            "mean": None,
            "std": 0.0,
            "span": 0.0,
            "relative_span": 0.0,
            "mean_abs_step": 0.0,
            "direction_flips": 0,
            "score": 0.0,
        }
    mean = statistics.fmean(values)
    std = statistics.pstdev(values) if len(values) >= 2 else 0.0
    span = max(values) - min(values)
    base = max(abs(mean), 1e-6)
    relative_span = span / base
    steps = [abs(values[i] - values[i - 1]) for i in range(1, len(values))]
    mean_abs_step = statistics.fmean(steps) if steps else 0.0
    diffs = [values[i] - values[i - 1] for i in range(1, len(values))]
    signs = [1 if d > 1e-9 else -1 if d < -1e-9 else 0 for d in diffs]
    direction_flips = 0
    last = 0
    for sign in signs:
        if sign == 0:
            continue
        if last and sign != last:
            direction_flips += 1
        last = sign
    normalized_std = std / base
    normalized_step = mean_abs_step / base if base > 0 else mean_abs_step
    score = min(100.0, normalized_std * 35.0 + relative_span * 18.0 + normalized_step * 22.0 + direction_flips * 8.0)
    return {
        "count": len(values),
        "mean": round(mean, 6),
        "std": round(std, 6),
        "span": round(span, 6),
        "relative_span": round(relative_span, 6),
        "mean_abs_step": round(mean_abs_step, 6),
        "direction_flips": direction_flips,
        "score": round(score, 2),
    }


def compute_coin_drift(entries: list[dict[str, Any]]) -> dict[str, Any]:
    recent = sorted(entries, key=lambda item: str(item.get("generated_at_utc") or ""))
    per_param: dict[str, Any] = {}
    param_scores: list[float] = []
    for key in PARAM_KEYS:
        values = []
        for item in recent:
            params = item.get("params") if isinstance(item.get("params"), dict) else {}
            value = _safe_float(params.get(key))
            if value is not None:
                values.append(value)
        stats = _calc_param_stats(values)
        per_param[key] = stats
        if stats["count"] > 0:
            param_scores.append(float(stats["score"]))

    score = round(statistics.fmean(param_scores), 2) if param_scores else 0.0
    reasons: list[str] = []
    unstable = False
    if score >= 60.0:
        unstable = True
        reasons.append(f"drift_score={score} >= 60")
    for key in ("omega_low_mult", "omega_low_floor", "edge_mult"):
        stats = per_param.get(key) or {}
        if float(stats.get("score", 0.0) or 0.0) >= 70.0:
            unstable = True
            reasons.append(f"{key}.score={stats.get('score')} >= 70")
        if int(stats.get("direction_flips", 0) or 0) >= 3:
            unstable = True
            reasons.append(f"{key}.direction_flips={stats.get('direction_flips')} >= 3")

    return {
        "history_size": len(recent),
        "drift_score": score,
        "unstable": unstable,
        "reasons": reasons,
        "per_param": per_param,
        "recent_runs": [
            {
                "generated_at_utc": str(item.get("generated_at_utc") or ""),
                "run_id": str(item.get("run_id") or ""),
                "params": item.get("params") if isinstance(item.get("params"), dict) else {},
                "metrics": item.get("metrics") if isinstance(item.get("metrics"), dict) else {},
            }
            for item in recent
        ],
    }


def build_drift_report(
    summary_path: Path,
    *,
    state_dir: Path,
    output_root: Path,
    recent_limit: int = 8,
) -> dict[str, Any]:
    summary = _read_json(summary_path)
    history_path = state_dir / "parameter_history.json"
    history = load_parameter_history(history_path)
    entries = history.get("entries") if isinstance(history.get("entries"), list) else []

    by_coin: dict[str, Any] = {}
    unstable_coins: list[str] = []
    for coin, *_ in iter_summary_rows(summary):
        coin_entries = [
            item for item in entries
            if isinstance(item, dict) and str(item.get("coin") or "").upper() == coin
        ][-max(recent_limit, 1):]
        drift = compute_coin_drift(coin_entries)
        by_coin[coin] = drift
        if drift["unstable"]:
            unstable_coins.append(coin)

    run_id = str(summary.get("run_id") or summary_path.parent.name or "")
    report = {
        "generated_at_utc": _utc_iso(),
        "run_id": run_id,
        "summary_path": str(summary_path),
        "parameter_history_path": str(history_path),
        "recent_limit": recent_limit,
        "unstable_coins": unstable_coins,
        "by_coin": by_coin,
    }
    out_path = output_root / DRIFT_OUTPUT_DIRNAME / run_id / "drift_report.json"
    _write_json(out_path, report)
    report["report_path"] = str(out_path)
    return report


def _load_window_df(coin: str, window_days: int | None):
    import polars as pl
    from run_v5 import load_data

    df = load_data(coin)
    if window_days is None:
        return df
    max_ts = int(df["timestamp"].max())
    start_ms = max_ts - int(window_days * 24 * 60 * 60 * 1000)
    return df.filter(pl.col("timestamp") >= start_ms)


def evaluate_candidate_metrics(
    coin: str,
    params: dict[str, Any],
    *,
    window_days: int | None,
) -> dict[str, Any]:
    import polars as pl
    from engine.backtest import (
        bt_v4,
        calc_metrics,
        filter_signals_post_vpe,
        gen_edge_touch_signals,
        precompute,
        vpe_filter_signals,
    )
    from run_v5 import load_config

    base_cfg = load_config(coin)
    df = _load_window_df(coin, window_days)
    if len(df) < 100:
        return {"ok": False, "error": f"insufficient_data:{len(df)}"}

    sig = base_cfg["signal"]
    exit_rules = copy.deepcopy(base_cfg.get("exit_rules") or {})
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    omega_low = max(sig["omega_range"][0] * float(params["omega_low_mult"]), float(params["omega_low_floor"]))
    omega_high = sig["omega_range"][1]
    edge_thr = sig["edge_threshold"] * float(params["edge_mult"])
    vol_max = sig.get("volume_ratio_max", 1.0) * float(params["vol_mult"])
    confirm_bars = int(params["confirm_bars"])

    sig_r, sig_s = gen_edge_touch_signals(ind["h_max_4h"], ind["l_min_4h"], ind["c"], edge_thr)
    sig_r, sig_s, _ = vpe_filter_signals(
        ind["o"], ind["h"], ind["lo"], ind["c"], ind["v"], ind["regime_state"], sig_r, sig_s
    )
    sig_r, sig_s = filter_signals_post_vpe(
        sig_r,
        sig_s,
        ind["omega"],
        ind["is_event"],
        ind["vol_ratio"],
        ind["kappa_mom5"],
        ind["adx"],
        ind["pdi"],
        ind["mdi"],
        omega_low,
        omega_high,
        vol_max,
        sig.get("kappa_direction_filter", True),
        sig.get("adx_filter", False),
        sig.get("adx_threshold", 25.0),
    )
    if len(sig_r) == 0:
        return {"ok": False, "error": "no_signals"}

    prs = bt_v4(
        ind["h"],
        ind["lo"],
        ind["c"],
        ind["o"],
        sig_r,
        sig_s,
        atr_sl=exit_rules.get("atr_sl_multiplier", 20.0),
        atr_period=exit_rules.get("atr_period", 60),
        trail_step=exit_rules.get("trailing_step", 0.3128),
        max_rr=exit_rules.get("max_rr", 4.5),
        cooldown=exit_rules.get("cooldown_bars", 40),
        confirm_bars=confirm_bars,
        max_hold_bars=exit_rules.get("max_hold_bars", 1920),
        cost_per_side=base_cfg["cost_model"]["total_per_side"],
    )
    if len(prs) == 0:
        return {"ok": False, "error": "no_trades"}

    m = calc_metrics(prs, years, risk_pct=0.05)
    return {
        "ok": True,
        "n_trades": int(m.get("n_trades", 0) or 0),
        "wr_pct": round(float(m.get("wr", 0.0) or 0.0) * 100.0, 2),
        "pf": round(float(m.get("pf", 0.0) or 0.0), 2),
        "max_cl": int(m.get("max_cl", 0) or 0),
        "dd_pct": round(float(m.get("dd_pct", 0.0) or 0.0), 2),
        "ann_pct": round(float(m.get("ann_pct", 0.0) or 0.0), 2),
        "avg_R": round(float(m.get("avg_R", 0.0) or 0.0), 4),
        "r_dd": round(float(m.get("r_dd", 0.0) or 0.0), 4),
        "window_days": window_days,
        "bars": len(df),
    }


def classify_survival_result(
    metrics: dict[str, Any],
    *,
    min_trades: int,
    max_dd_pct: float,
    min_pf: float,
    min_ann_pct: float,
) -> dict[str, Any]:
    reasons: list[str] = []
    if metrics.get("ok") is not True:
        reasons.append(str(metrics.get("error") or "evaluation_failed"))
    else:
        if int(metrics.get("n_trades", 0) or 0) < int(min_trades):
            reasons.append(f"trades={metrics.get('n_trades')} < {min_trades}")
        if float(metrics.get("dd_pct", 0.0) or 0.0) > float(max_dd_pct):
            reasons.append(f"dd_pct={metrics.get('dd_pct')} > {max_dd_pct}")
        if float(metrics.get("pf", 0.0) or 0.0) < float(min_pf):
            reasons.append(f"pf={metrics.get('pf')} < {min_pf}")
        if float(metrics.get("ann_pct", 0.0) or 0.0) < float(min_ann_pct):
            reasons.append(f"ann_pct={metrics.get('ann_pct')} < {min_ann_pct}")
    return {
        "pass": len(reasons) == 0,
        "reasons": reasons,
    }


def build_survival_guard_report(
    summary_path: Path,
    *,
    output_root: Path,
    coins: list[str] | None = None,
    windows: list[str] | None = None,
) -> dict[str, Any]:
    summary = _read_json(summary_path)
    run_id = str(summary.get("run_id") or summary_path.parent.name or "")
    selected = {str(c).upper() for c in (coins or []) if str(c).strip()}
    windows = windows or ["180d", "4y"]

    by_coin: dict[str, Any] = {}
    blocked_coins: dict[str, list[str]] = {}
    for coin, _row, best, _metrics in iter_summary_rows(summary):
        if selected and coin not in selected:
            continue
        params = best.get("params") if isinstance(best.get("params"), dict) else {}
        coin_report = {"params": _param_vector(params), "windows": {}}
        for window_name in windows:
            window_cfg = SURVIVAL_WINDOWS[window_name]
            metrics = evaluate_candidate_metrics(
                coin,
                params,
                window_days=window_cfg["window_days"],  # type: ignore[index]
            )
            verdict = classify_survival_result(
                metrics,
                min_trades=int(window_cfg["min_trades"]),  # type: ignore[arg-type]
                max_dd_pct=float(window_cfg["max_dd_pct"]),  # type: ignore[arg-type]
                min_pf=float(window_cfg["min_pf"]),  # type: ignore[arg-type]
                min_ann_pct=float(window_cfg["min_ann_pct"]),  # type: ignore[arg-type]
            )
            coin_report["windows"][window_name] = {
                "thresholds": window_cfg,
                "metrics": metrics,
                **verdict,
            }
            if verdict["pass"] is False:
                blocked_coins.setdefault(coin, []).extend(
                    [f"{window_name}:{reason}" for reason in verdict["reasons"]]
                )
        by_coin[coin] = coin_report

    report = {
        "generated_at_utc": _utc_iso(),
        "run_id": run_id,
        "summary_path": str(summary_path),
        "windows": windows,
        "blocked_coins": blocked_coins,
        "by_coin": by_coin,
    }
    out_path = output_root / SURVIVAL_OUTPUT_DIRNAME / run_id / "survival_guard.json"
    _write_json(out_path, report)
    report["report_path"] = str(out_path)
    return report
