#!/usr/bin/env python3

from __future__ import annotations

import json
from pathlib import Path

import polars as pl

from engine.backtest import bt_v4, calc_metrics, gen_signals, precompute

ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "data" / "btc_futures_3m_4y.parquet"


def main() -> None:
    df = pl.read_parquet(DATA_FILE)
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    omega_range = [1.0, 3.0]
    edge_threshold = 0.005
    volume_ratio_max = 0.25
    atr_sl_multiplier = 35.0
    trailing_step = 0.2
    max_rr = 3.5
    cooldown_bars = 40

    confirms = [4, 5, 6]
    max_holds = [1440, 1920, 2880]

    sr, ss = gen_signals(
        ind["omega"], ind["is_event"], ind["vol_ratio"],
        ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"],
        ind["c"], ind["adx"], ind["pdi"], ind["mdi"],
        omega_range[0], omega_range[1], volume_ratio_max, edge_threshold, False, False, 20.0,
    )

    found = []
    for confirm in confirms:
        for max_hold in max_holds:
            prs = bt_v4(
                ind["h"], ind["lo"], ind["c"], ind["o"],
                sr, ss,
                atr_sl_multiplier, 60, trailing_step, max_rr,
                cooldown_bars, confirm, max_hold, 0.0006,
            )
            if len(prs) < 40:
                continue
            m = calc_metrics(prs, years, 0.05)
            if not m:
                continue
            print(
                f"confirm={confirm} max_hold={max_hold} wr={m['wr']*100:.2f}% pf={m['pf']:.2f} cl={m['max_cl']} dd={m['dd_pct']:.1f}% ann={m['ann_pct']:.1f}% nyr={m['n_yr']:.1f}"
            )
            if (
                round(float(m["wr"]), 3) == 0.757
                and round(float(m["pf"]), 2) == 5.18
                and int(m["max_cl"]) == 3
                and round(float(m["dd_pct"]), 1) == 7.4
            ):
                found.append({"confirm_bars": confirm, "max_hold_bars": max_hold, "metrics": m})

    print("FOUND")
    print(json.dumps(found, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
