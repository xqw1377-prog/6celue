#!/usr/bin/env python3

from __future__ import annotations

import json
from pathlib import Path

import polars as pl

from engine.backtest import bt_v4, calc_metrics, gen_signals, precompute

ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "data" / "eth_futures_3m_4y.parquet"
CONFIG_FILE = ROOT / "config" / "strategies" / "eth02_golden.json"
BASELINE_WR = 0.7347
BASELINE_PF = 8.37
BASELINE_CL = 3
BASELINE_DD = 5.2


def load_base_config() -> dict:
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def main() -> None:
    df = pl.read_parquet(DATA_FILE)
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    base = load_base_config()
    best_score = float("-inf")
    best_metrics = None
    best_params = None

    omega_lows = [1.0, 1.1, 1.2, 1.25, 1.3, 1.35, 1.4]
    omega_highs = [2.5, 2.8, 3.0, 3.2, 3.5, 4.0]
    edges = [0.002, 0.0025, 0.003, 0.0035, 0.004]
    vol_maxes = [0.15, 0.18, 0.2, 0.22, 0.25]
    atr_sls = [28.0, 30.0, 32.0, 35.0, 38.0]
    trails = [0.15, 0.2, 0.25]
    max_rrs = [1.8, 2.0, 2.2, 2.5, 3.0]
    cooldowns = [18, 20, 22, 25, 30]
    confirms = [3, 4, 5]
    max_holds = [1440, 1920, 2400, 2880]

    for ol in omega_lows:
        for oh in omega_highs:
            if oh <= ol:
                continue
            for edge in edges:
                for vol_max in vol_maxes:
                    try:
                        sr, ss = gen_signals(
                            ind["omega"], ind["is_event"], ind["vol_ratio"],
                            ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"],
                            ind["c"], ind["adx"], ind["pdi"], ind["mdi"],
                            ol, oh, vol_max, edge, False, False, 20.0,
                        )
                    except Exception:
                        continue

                    if len(sr) < 40:
                        continue

                    for atr_sl in atr_sls:
                        for trail in trails:
                            for max_rr in max_rrs:
                                for cooldown in cooldowns:
                                    for confirm in confirms:
                                        for max_hold in max_holds:
                                            try:
                                                prs = bt_v4(
                                                    ind["h"], ind["lo"], ind["c"], ind["o"],
                                                    sr, ss,
                                                    atr_sl, 60, trail, max_rr,
                                                    cooldown, confirm, max_hold, 0.0006,
                                                )
                                            except Exception:
                                                continue

                                            if len(prs) < 40:
                                                continue

                                            m = calc_metrics(prs, years, 0.05)
                                            if not m:
                                                continue

                                            wr = float(m["wr"])
                                            pf = float(m["pf"])
                                            cl = int(m["max_cl"])
                                            dd = float(m["dd_pct"])
                                            ann = float(m["ann_pct"])
                                            nyr = float(m["n_yr"])

                                            if pf < BASELINE_PF or cl > BASELINE_CL or dd > BASELINE_DD or nyr < 120:
                                                continue

                                            hard_bonus = 0.0
                                            if wr > BASELINE_WR:
                                                hard_bonus += 2000.0
                                            if wr >= BASELINE_WR + 0.01:
                                                hard_bonus += 1500.0
                                            if pf >= BASELINE_PF + 0.3:
                                                hard_bonus += 700.0
                                            if dd <= BASELINE_DD - 0.2:
                                                hard_bonus += 600.0
                                            if cl <= 2:
                                                hard_bonus += 300.0

                                            score = (
                                                hard_bonus
                                                + wr * 5000.0
                                                + min(pf, 12.0) * 150.0
                                                + (6.0 - min(dd, 6.0)) * 220.0
                                                + (5.0 - min(cl, 5)) * 120.0
                                                + min(ann, 500.0) * 0.2
                                            )

                                            if score > best_score:
                                                best_score = score
                                                best_metrics = m
                                                best_params = {
                                                    "omega_range": [ol, oh],
                                                    "edge_threshold": edge,
                                                    "volume_ratio_max": vol_max,
                                                    "atr_sl_multiplier": atr_sl,
                                                    "trailing_step": trail,
                                                    "max_rr": max_rr,
                                                    "cooldown_bars": cooldown,
                                                    "confirm_bars": confirm,
                                                    "max_hold_bars": max_hold,
                                                }
                                                print(
                                                    f"ETH candidate wr={wr*100:.2f}% pf={pf:.2f} cl={cl} dd={dd:.1f}% ann={ann:.1f}% nyr={nyr:.1f} params={best_params}",
                                                    flush=True,
                                                )

    print("=" * 90)
    print("BEST PARAMS")
    print(best_params)
    print("BEST METRICS")
    print(best_metrics)

    if best_params and best_metrics:
        updated = json.loads(json.dumps(base))
        updated["signal"]["omega_range"] = best_params["omega_range"]
        updated["signal"]["edge_threshold"] = best_params["edge_threshold"]
        updated["signal"]["volume_ratio_max"] = best_params["volume_ratio_max"]
        updated["exit_rules"]["atr_sl_multiplier"] = best_params["atr_sl_multiplier"]
        updated["exit_rules"]["trailing_step"] = best_params["trailing_step"]
        updated["exit_rules"]["max_rr"] = best_params["max_rr"]
        updated["exit_rules"]["cooldown_bars"] = best_params["cooldown_bars"]
        updated["exit_rules"]["confirm_bars"] = best_params["confirm_bars"]
        updated["exit_rules"]["max_hold_bars"] = best_params["max_hold_bars"]
        out_file = ROOT / "eth_wr_push_candidate.json"
        with open(out_file, "w", encoding="utf-8") as f:
            json.dump({"params": best_params, "metrics": best_metrics, "config": updated}, f, ensure_ascii=False, indent=2)
        print(f"Saved candidate to: {out_file}")


if __name__ == "__main__":
    main()
