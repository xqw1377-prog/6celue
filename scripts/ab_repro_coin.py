from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _git_head(repo: Path) -> str:
    try:
        out = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(repo))
        return out.decode("utf-8", "ignore").strip()
    except Exception:
        return ""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", type=str, default=".", help="Target repo root (imports run_v5 from here)")
    ap.add_argument("--coin", type=str, required=True)
    ap.add_argument("--mode", choices=("v5", "legacy"), default="v5")
    ap.add_argument("--config-override", type=str, default="", help="Override strategy json path")
    ap.add_argument("--data-override", type=str, default="", help="Override parquet data path")
    ap.add_argument("--cutoff-baseline", type=str, default="")
    ap.add_argument("--start-date", type=str, default="", help="UTC date YYYY-MM-DD (inclusive)")
    ap.add_argument("--end-date", type=str, default="", help="UTC date YYYY-MM-DD (exclusive)")
    ap.add_argument("--out", type=str, default="")
    args = ap.parse_args()

    repo = Path(args.repo).resolve()
    os.chdir(str(repo))
    if str(repo) not in sys.path:
        sys.path.insert(0, str(repo))

    from engine.backtest import precompute
    from run_v5 import COIN_MAP, load_data, run_coin

    coin = str(args.coin).strip().upper()
    if coin not in COIN_MAP:
        raise SystemExit(f"Unknown coin: {coin}")

    cutoff_baseline = str(args.cutoff_baseline or "").strip()
    cut_ts_ms = None
    if cutoff_baseline:
        obj = json.loads(Path(cutoff_baseline).resolve().read_text(encoding="utf-8"))
        rows = obj.get("rows") or []
        for r in rows:
            if str(r.get("coin") or "").strip().upper() == coin:
                mx = str(r.get("data_max_utc") or "").strip()
                if mx:
                    dt = datetime.fromisoformat(mx)
                    cut_ts_ms = int(dt.timestamp() * 1000)
                break

    start_date = str(args.start_date or "").strip()
    end_date = str(args.end_date or "").strip()
    start_ts_ms = None
    end_excl_ts_ms = None
    if start_date:
        dt = datetime.strptime(start_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        start_ts_ms = int(dt.timestamp() * 1000)
    if end_date:
        dt = datetime.strptime(end_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        end_excl_ts_ms = int(dt.timestamp() * 1000)

    try:
        from run_v5 import jit_warmup

        jit_warmup()
    except Exception:
        pass

    cfg_override = str(args.config_override or "").strip()
    if cfg_override:
        cfg_path = Path(cfg_override).resolve()
        cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        cfg_path_rel = str(cfg_path)
    else:
        from run_v5 import load_config

        cfg = load_config(coin)
        cfg_path = Path("config") / "strategies" / COIN_MAP[coin][0]
        cfg_path_rel = str(cfg_path)

    data_override = str(args.data_override or "").strip()
    if data_override:
        data_path = Path(data_override).resolve()
        import polars as pl

        df = pl.read_parquet(data_path)
        data_path_rel = str(data_path)
    else:
        df = load_data(coin)
        data_path = Path("data") / COIN_MAP[coin][1]
        data_path_rel = str(data_path)

    if start_ts_ms is not None:
        import polars as pl

        df = df.filter(pl.col("timestamp") >= int(start_ts_ms))
    if end_excl_ts_ms is not None:
        import polars as pl

        df = df.filter(pl.col("timestamp") < int(end_excl_ts_ms))
    if cut_ts_ms:
        import polars as pl

        df = df.filter(pl.col("timestamp") <= int(cut_ts_ms))
    ind = precompute(df)

    sig = cfg["signal"]
    ex = cfg.get("exit_rules") or cfg.get("exit") or {}
    risk_cfg = cfg.get("risk") or {}
    cost_per_side = cfg["cost_model"]["total_per_side"]
    atr_sl = ex.get("atr_sl_multiplier", ex.get("atr_sl"))
    atr_period = ex.get("atr_period", 60)
    trail = ex.get("trailing_step")
    max_rr = ex.get("max_rr")
    cooldown = ex.get("cooldown_bars")
    confirm = ex.get("confirm_bars", 1)
    max_hold = ex.get("max_hold_bars")
    risk_pct = ex.get("risk_pct", risk_cfg.get("risk_pct", 0.05))

    n_bars = len(df)
    years = n_bars / (365.25 * 24 * 20)

    if args.mode == "v5":
        m = run_coin(coin, verbose=False, cfg=cfg, precomputed=(df, ind))
        if not m:
            raise SystemExit("run_coin returned empty metrics")
        n_signals = None
    else:
        from engine.backtest import bt_v4, calc_metrics, gen_signals

        omega_low = float(sig["omega_range"][0])
        omega_high = float(sig["omega_range"][1])
        edge_thr = float(sig["edge_threshold"])
        use_kf = bool(sig.get("kappa_direction_filter", False))
        use_af = bool(sig.get("adx_filter", False))
        adx_threshold = float(sig.get("adx_threshold", 25.0))
        vol_max = float(sig["volume_ratio_max"])

        sig_r, sig_s = gen_signals(
            ind["omega"],
            ind["is_event"],
            ind["vol_ratio"],
            ind["h_max_4h"],
            ind["l_min_4h"],
            ind["kappa_mom5"],
            ind["c"],
            ind["adx"],
            ind["pdi"],
            ind["mdi"],
            omega_low,
            omega_high,
            vol_max,
            edge_thr,
            use_kf,
            use_af,
            adx_threshold,
        )
        n_signals = int(len(sig_r))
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
        m = calc_metrics(prs, years, risk_pct)
        if not m:
            raise SystemExit("legacy calc_metrics returned empty metrics")

    out = {
        "repo": str(repo),
        "git_sha": _git_head(repo),
        "coin": coin,
        "mode": args.mode,
        "cutoff_baseline": str(Path(cutoff_baseline).resolve()) if cutoff_baseline else "",
        "cutoff_ts_ms": cut_ts_ms or 0,
        "start_date": start_date,
        "end_date": end_date,
        "start_ts_ms": start_ts_ms or 0,
        "end_excl_ts_ms": end_excl_ts_ms or 0,
        "config_file": cfg_path_rel,
        "config_size": cfg_path.stat().st_size if cfg_path.exists() else 0,
        "config_sha256": _sha256_file(cfg_path) if cfg_path.exists() else "",
        "data_file": data_path_rel,
        "data_size": data_path.stat().st_size if data_path.exists() else 0,
        "data_sha256": _sha256_file(data_path) if data_path.exists() else "",
        "n_signals": n_signals,
        "metrics": {
            "wr_pct": round(float(m["wr"]) * 100.0, 2),
            "pf": float(m["pf"]),
            "max_cl": int(m["max_cl"]),
            "dd_pct": float(m["dd_pct"]),
            "ann_pct": float(m["ann_pct"]),
            "r_dd": float(m["r_dd"]),
            "n_trades": int(m["n_trades"]),
        },
    }

    s = json.dumps(out, ensure_ascii=False, indent=2)
    print(s, flush=True)
    if str(args.out).strip():
        p = Path(args.out).resolve()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(s + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
