#!/usr/bin/env python3

from __future__ import annotations

import json
from pathlib import Path

import polars as pl

from engine.backtest import bt_v4, calc_metrics, gen_signals, precompute

ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "data" / "bnb_futures_3m_4y.parquet"
CONFIG_FILE = ROOT / "config" / "strategies" / "bnb02_golden.json"
BASELINE_WR = 0.749
BASELINE_PF = 4.32
BASELINE_CL = 4
BASELINE_DD = 10.0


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

    omega_lows = [1.0, 1.1, 1.2, 1.3, 1.4, 1.5]
    omega_highs = [3.0, 3.5, 4.0, 4.5, 5.0]
    edges = [0.003, 0.0035, 0.004, 0.0045, 0.005]
    vol_maxes = [0.18, 0.2, 0.22, 0.25, 0.28, 0.3]
    atr_sls = [22.0, 25.0, 28.0, 30.0, 35.0]
    trails = [0.15, 0.2, 0.25, 0.3]
    max_rrs = [2.0, 2.5, 3.0, 3.5, 4.0]
    cooldowns = [18, 20, 25, 30, 35]
    confirms = [3, 4, 5, 6]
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

                                            if wr < 0.735 or pf < 4.2 or cl > 4 or dd > 11.5 or nyr < 100:
                                                continue

                                            hard_bonus = 0.0
                                            if pf >= 5.0:
                                                hard_bonus += 1800.0
                                            if wr >= 0.75:
                                                hard_bonus += 1200.0
                                            if cl <= 3:
                                                hard_bonus += 900.0
                                            if dd <= 9.0:
                                                hard_bonus += 800.0
                                            if dd <= BASELINE_DD:
                                                hard_bonus += 500.0

                                            score = (
                                                hard_bonus
                                                + wr * 3800.0
                                                + min(pf, 10.0) * 220.0
                                                + (12.0 - min(dd, 12.0)) * 100.0
                                                + (6.0 - min(cl, 6)) * 160.0
                                                + min(ann, 400.0) * 0.4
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
                                                    f"BNB candidate wr={wr*100:.2f}% pf={pf:.2f} cl={cl} dd={dd:.1f}% ann={ann:.1f}% nyr={nyr:.1f} params={best_params}",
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
        out_file = ROOT / "bnb_quality_push_candidate.json"
        with open(out_file, "w", encoding="utf-8") as f:
            json.dump({"params": best_params, "metrics": best_metrics, "config": updated}, f, ensure_ascii=False, indent=2)
        print(f"Saved candidate to: {out_file}")


if __name__ == "__main__":
    main()
