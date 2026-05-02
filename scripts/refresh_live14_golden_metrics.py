import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5

COINS = [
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


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, obj: dict) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _format_description(display: str, m: dict, sig: dict, ex: dict) -> str:
    return (
        f"{display} (offline refresh). "
        f"WR={m['wr']*100:.1f}%, PF={m['pf']:.2f}, CL={m['max_cl']}, DD={m['dd_pct']:.1f}%, Ann={m['ann_pct']:.1f}%. "
        f"atr={ex.get('atr_sl_multiplier')}+trail={ex.get('trailing_step')}+max_rr={ex.get('max_rr')}+cd={ex.get('cooldown_bars')}+cf={ex.get('confirm_bars')}, "
        f"omega={sig.get('omega_range')}, vol_max={sig.get('volume_ratio_max')}, edge={sig.get('edge_threshold')}."
    )


def _apply_metrics(cfg: dict, m: dict) -> None:
    bm = cfg.get("backtest_metrics_rmultiple") or {}
    bm["method"] = bm.get("method") or "R-multiple (含成本 fee=0.04%+slip=0.02%)"
    bm["trades_per_year"] = float(m["n_yr"])
    bm["years"] = float(m["years"])
    bm["total_R"] = float(m["total_R"])
    bm["avg_R"] = float(m["avg_R"])
    bm["win_rate"] = float(m["wr"])
    bm["profit_factor"] = float(m["pf"])
    bm["max_consec_loss"] = int(m["max_cl"])
    rst = bm.get("risk_scaling_table") or {}
    r5 = rst.get("risk_5pct") or {}
    r5["ann_ret_pct"] = float(m["ann_pct"])
    r5["max_dd_pct"] = float(m["dd_pct"])
    r5["ret_dd"] = float(m["r_dd"])
    rst["risk_5pct"] = r5
    bm["risk_scaling_table"] = rst
    cfg["backtest_metrics_rmultiple"] = bm

    vp = cfg.get("vs_previous") or {}
    v5 = vp.get("v5_new") or {}
    v5["atr"] = float(m.get("atr_sl") or (cfg.get("exit_rules") or {}).get("atr_sl_multiplier") or 0.0)
    v5["trail"] = float(m.get("trail") or (cfg.get("exit_rules") or {}).get("trailing_step") or 0.0)
    v5["n_yr"] = float(m["n_yr"])
    v5["ann_pct"] = float(m["ann_pct"])
    v5["dd_pct"] = float(m["dd_pct"])
    v5["r_dd"] = float(m["r_dd"])
    v5["wr"] = float(m["wr"])
    v5["max_cl"] = int(m["max_cl"])
    vp["v5_new"] = v5
    cfg["vs_previous"] = vp


def main() -> None:
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ["PYTHONUNBUFFERED"] = "1"
    os.environ["VPE_DECISION_ENABLE"] = os.environ.get("VPE_DECISION_ENABLE") or "1"
    os.environ["VPE_DYNAMIC_THRESH_ENABLE"] = os.environ.get("VPE_DYNAMIC_THRESH_ENABLE") or "1"
    os.environ["VPE_DYNAMIC_TREND_PCTL"] = os.environ.get("VPE_DYNAMIC_TREND_PCTL") or "90"
    os.environ["VPE_VACUUM_ENABLE"] = os.environ.get("VPE_VACUUM_ENABLE") or "0"
    os.environ["VPE_RECHECK_ENABLE"] = os.environ.get("VPE_RECHECK_ENABLE") or "1"

    if hasattr(run_v5, "jit_warmup"):
        print("JIT warmup...", flush=True)
        run_v5.jit_warmup()

    for coin in COINS:
        print(f"Running {coin}...", flush=True)
        path = Path(f"config/strategies/{coin.lower()}02_golden.json")
        cfg = _load_json(path)
        ex = cfg.get("exit_rules") or {}
        ex["risk_pct"] = 0.05
        cfg["exit_rules"] = ex

        m = run_v5.run_coin(coin, verbose=False)
        if not m:
            raise RuntimeError(f"run_coin returned empty metrics: {coin}")

        _apply_metrics(cfg, m)
        sig = cfg.get("signal") or {}
        cfg["description"] = _format_description(cfg.get("display_name") or coin, m, sig, ex)
        _write_json(path, cfg)
        print(f"Refreshed {coin}: ann={m['ann_pct']:.1f}% dd={m['dd_pct']:.1f}% pf={m['pf']:.2f} wr={m['wr']*100:.1f}%", flush=True)


if __name__ == "__main__":
    main()

