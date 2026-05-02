#!/usr/bin/env python3

from __future__ import annotations

import json
from pathlib import Path

import polars as pl

from engine.backtest import bt_v4, calc_metrics, gen_signals, precompute

ROOT = Path(__file__).resolve().parent
COINS = ["XRP", "DOGE", "BNB"]


def load_config(coin: str) -> dict:
    path = ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def run_backtest(coin: str, cfg: dict) -> dict:
    data_file = ROOT / "data" / f"{coin.lower()}_futures_3m_4y.parquet"
    df = pl.read_parquet(data_file)
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    sig = cfg["signal"]
    ex = cfg["exit_rules"]
    cost = float(cfg["cost_model"]["total_per_side"])

    sig_r, sig_s = gen_signals(
        ind["omega"], ind["is_event"], ind["vol_ratio"],
        ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"], ind["c"],
        ind.get("adx"), ind.get("pdi"), ind.get("mdi"),
        float(sig["omega_range"][0]), float(sig["omega_range"][1]),
        float(sig["volume_ratio_max"]), float(sig["edge_threshold"]),
        bool(sig.get("kappa_direction_filter", False)),
        bool(sig.get("adx_filter", False)),
        float(sig.get("adx_threshold", 25.0)),
    )

    prs = bt_v4(
        ind["h"], ind["lo"], ind["c"], ind["o"],
        sig_r, sig_s,
        float(ex["atr_sl_multiplier"]), int(ex["atr_period"]), float(ex["trailing_step"]), float(ex["max_rr"]),
        int(ex["cooldown_bars"]), int(ex["confirm_bars"]), int(ex["max_hold_bars"]), cost,
    )
    return calc_metrics(prs, years, float(ex.get("risk_pct", 0.05)))


def main() -> None:
    print("=" * 100)
    print("Verify Current XRP / DOGE / BNB Golden Configs")
    print("=" * 100)

    for coin in COINS:
        cfg = load_config(coin)
        m = run_backtest(coin, cfg)
        stored = cfg["backtest_metrics_rmultiple"]
        stored_risk = stored["risk_scaling_table"]["risk_5pct"]

        bt_wr = round(float(m["wr"]) * 100, 2)
        bt_pf = round(float(m["pf"]), 2)
        bt_cl = int(m["max_cl"])
        bt_dd = round(float(m["dd_pct"]), 2)

        cfg_wr = round(float(stored["win_rate"]) * 100, 2)
        cfg_pf = round(float(stored["profit_factor"]), 2)
        cfg_cl = int(stored["max_consec_loss"])
        cfg_dd = round(float(stored_risk["max_dd_pct"]), 2)

        ok = bt_wr == cfg_wr and bt_pf == cfg_pf and bt_cl == cfg_cl and bt_dd == cfg_dd

        print(f"[{coin}] {'MATCH' if ok else 'MISMATCH'}")
        print(f"  backtest: WR={bt_wr:.2f}% PF={bt_pf:.2f} CL={bt_cl} DD={bt_dd:.2f}%")
        print(f"  config:   WR={cfg_wr:.2f}% PF={cfg_pf:.2f} CL={cfg_cl} DD={cfg_dd:.2f}%")
        print(f"  trades={m['n_trades']} n_yr={m['n_yr']} ann={m['ann_pct']} rdd={m['r_dd']}")
        print()


if __name__ == "__main__":
    main()
