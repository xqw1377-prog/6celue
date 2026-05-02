from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _git(cmd: list[str], *, cwd: Path) -> str:
    try:
        out = subprocess.check_output(cmd, cwd=str(cwd))
        return out.decode("utf-8", "ignore").strip()
    except Exception:
        return ""


def _git_head(cwd: Path) -> str:
    return _git(["git", "rev-parse", "HEAD"], cwd=cwd)


def _git_branch(cwd: Path) -> str:
    return _git(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=cwd)


def _git_lfs_oid_for(rel_path: str, *, cwd: Path) -> str:
    s = _git(["git", "lfs", "ls-files"], cwd=cwd)
    if not s:
        return ""
    rp = rel_path.replace("\\", "/").strip()
    for line in s.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.endswith(f" {rp}") or line.endswith(f"\t{rp}"):
            return line.split(" ", 1)[0].strip()
    return ""


def _parse_utc_date(s: str, *, is_end_exclusive: bool) -> int | None:
    ss = str(s or "").strip()
    if not ss:
        return None
    dt = datetime.strptime(ss, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000) + (1 if is_end_exclusive else 0)


def _cutoff_ts_ms_from_baseline_json(baseline_json: Path, coin: str) -> int | None:
    obj = json.loads(baseline_json.read_text(encoding="utf-8"))
    rows = obj.get("rows") or []
    for r in rows:
        if str(r.get("coin") or "").strip().upper() != coin:
            continue
        mx = str(r.get("data_max_utc") or "").strip()
        if not mx:
            return None
        dt = datetime.fromisoformat(mx)
        return int(dt.timestamp() * 1000)
    return None


def _capture_env(keys: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k in keys:
        if k in os.environ:
            out[k] = str(os.environ.get(k) or "")
    return out


@dataclass(frozen=True)
class DataVariant:
    label: str
    data_path: Path


def _run_one(
    *,
    coin: str,
    cfg: dict,
    df,
    cutoff_ts_ms: int | None,
    window_start_ms: int | None,
    window_end_excl_ms: int | None,
    mode: str,
) -> dict:
    import polars as pl

    from engine.backtest import bt_v4, calc_metrics, gen_signals, precompute
    from run_v5 import run_coin as run_coin_v5

    d = df
    if window_start_ms is not None:
        d = d.filter(pl.col("timestamp") >= int(window_start_ms))
    if window_end_excl_ms is not None:
        d = d.filter(pl.col("timestamp") < int(window_end_excl_ms))
    if cutoff_ts_ms is not None:
        d = d.filter(pl.col("timestamp") <= int(cutoff_ts_ms))

    ind = precompute(d)
    n_bars = len(d)
    years = n_bars / (365.25 * 24 * 20)

    sig = cfg["signal"]
    ex = cfg.get("exit_rules") or cfg.get("exit") or {}
    risk_cfg = cfg.get("risk") or {}

    atr_sl = ex.get("atr_sl_multiplier", ex.get("atr_sl"))
    atr_period = ex.get("atr_period", 60)
    trail = ex.get("trailing_step")
    max_rr = ex.get("max_rr")
    cooldown = ex.get("cooldown_bars")
    confirm = ex.get("confirm_bars", 1)
    max_hold = ex.get("max_hold_bars")
    risk_pct = ex.get("risk_pct", risk_cfg.get("risk_pct", 0.05))
    cost_per_side = cfg["cost_model"]["total_per_side"]

    if mode == "v5":
        m = run_coin_v5(coin, verbose=False, cfg=cfg, precomputed=(d, ind))
        if not m:
            raise RuntimeError("run_coin(v5) returned empty metrics")
        return {
            "mode": "v5",
            "n_bars": int(n_bars),
            "years": float(years),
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
        raise RuntimeError("calc_metrics(legacy) returned empty metrics")
    return {
        "mode": "legacy",
        "n_bars": int(n_bars),
        "years": float(years),
        "n_signals": int(len(sig_r)),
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--coin", required=True)
    ap.add_argument("--mode", choices=("v5", "legacy"), default="v5")
    ap.add_argument("--cutoff-baseline", type=str, default="")
    ap.add_argument("--start-date", type=str, default="")
    ap.add_argument("--end-date", type=str, default="")
    ap.add_argument("--github-data", type=str, default="", help="Optional path to github LFS parquet to A/B")
    ap.add_argument("--out-root", type=str, default="outputs/repro_packs")
    args = ap.parse_args()

    coin = str(args.coin).strip().upper()

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    from run_v5 import COIN_MAP, jit_warmup, load_config, load_data

    if coin not in COIN_MAP:
        raise SystemExit(f"Unknown coin: {coin}")

    jit_warmup()

    cfg_path = ROOT / "config" / "strategies" / COIN_MAP[coin][0]
    data_path = ROOT / "data" / COIN_MAP[coin][1]
    cfg = load_config(coin)

    run_ts = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_dir = (ROOT / args.out_root / f"{coin}_{run_ts}").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    (out_dir / "strategy.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    cutoff_baseline = str(args.cutoff_baseline or "").strip()
    cutoff_ts_ms = None
    if cutoff_baseline:
        cutoff_ts_ms = _cutoff_ts_ms_from_baseline_json(Path(cutoff_baseline).resolve(), coin)

    start_ms = _parse_utc_date(args.start_date, is_end_exclusive=False)
    end_excl_ms = _parse_utc_date(args.end_date, is_end_exclusive=True)

    env_keys = [
        "BACKTEST_START_TS_MS",
        "BACKTEST_END_TS_MS",
        "BACKTEST_START_DATE",
        "BACKTEST_END_DATE",
        "REPLAY_FEED_PATH",
        "VPE_POST_OMEGA_MODE",
        "VPE_POST_OMEGA_LOW_MULT",
        "VPE_POST_OMEGA_HIGH_MULT",
        "VPE_POST_VOL_DISABLE",
        "VPE_POST_VOL_MULT",
        "VPE_POST_VOL_MAX",
        "VPE_RECHECK",
        "VPE_RECHECK_ARM_BARS",
        "V5_DAILY_UNIVERSE_TOP_N",
        "OPEN_ALLOW_TIERS",
        "SIGNAL_TIER_S_OMEGA",
        "SIGNAL_TIER_A_OMEGA",
    ]

    variants: list[DataVariant] = [DataVariant(label="current_repo_data", data_path=data_path)]
    if str(args.github_data or "").strip():
        variants.append(DataVariant(label="github_lfs_data", data_path=Path(args.github_data).resolve()))

    runs: list[dict] = []
    t0 = time.time()
    for v in variants:
        import polars as pl

        df = pl.read_parquet(v.data_path)
        runs.append(
            {
                "label": v.label,
                "data_path": str(v.data_path),
                "data_size": int(v.data_path.stat().st_size) if v.data_path.exists() else 0,
                "data_sha256": _sha256_file(v.data_path) if v.data_path.exists() else "",
                "run_cutoff": _run_one(
                    coin=coin,
                    cfg=cfg,
                    df=df,
                    cutoff_ts_ms=cutoff_ts_ms,
                    window_start_ms=None,
                    window_end_excl_ms=None,
                    mode=str(args.mode),
                )
                if cutoff_baseline
                else None,
                "run_window": _run_one(
                    coin=coin,
                    cfg=cfg,
                    df=df,
                    cutoff_ts_ms=None,
                    window_start_ms=start_ms,
                    window_end_excl_ms=end_excl_ms,
                    mode=str(args.mode),
                )
                if (args.start_date or args.end_date)
                else None,
            }
        )

    meta = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "coin": coin,
        "mode": str(args.mode),
        "git": {
            "head": _git_head(ROOT),
            "branch": _git_branch(ROOT),
        },
        "python": sys.version.split()[0],
        "paths": {
            "strategy_path": str(cfg_path),
            "data_path": str(data_path),
        },
        "hashes": {
            "strategy_sha256": _sha256_file(cfg_path) if cfg_path.exists() else "",
            "data_sha256": _sha256_file(data_path) if data_path.exists() else "",
        },
        "lfs": {
            "strategy_oid": _git_lfs_oid_for(str(cfg_path.relative_to(ROOT)), cwd=ROOT),
            "data_oid": _git_lfs_oid_for(str(data_path.relative_to(ROOT)), cwd=ROOT),
        },
        "cutoff_baseline": cutoff_baseline,
        "cutoff_ts_ms": int(cutoff_ts_ms) if cutoff_ts_ms is not None else 0,
        "window": {
            "start_date": str(args.start_date or ""),
            "end_date": str(args.end_date or ""),
            "start_ts_ms": int(start_ms) if start_ms is not None else 0,
            "end_excl_ts_ms": int(end_excl_ms) if end_excl_ms is not None else 0,
        },
        "env": _capture_env(env_keys),
        "elapsed_sec": round(time.time() - t0, 2),
    }

    (out_dir / "manifest.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "runs.json").write_text(json.dumps(runs, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(str(out_dir), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

