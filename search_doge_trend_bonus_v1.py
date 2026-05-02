#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import polars as pl

from engine.backtest import (
    apply_signal_gates,
    bt_v4_entrybars_trace,
    bt_v4_entrybars_trace_typed,
    btc_master_series,
    calc_metrics,
    compute_atr_series,
    gen_signals,
    gen_trend_signals,
    merge_signals,
    precompute,
    regime_switch,
)

ROOT = Path(__file__).resolve().parent


def load_config(coin: str) -> dict:
    cfg_file = ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"
    with open(cfg_file, "r", encoding="utf-8") as f:
        return json.load(f)


def load_data(coin: str) -> pl.DataFrame:
    data_file = ROOT / "data" / f"{coin.lower()}_futures_3m_4y.parquet"
    return pl.read_parquet(data_file)


def _slice_ind(src: dict, n: int) -> dict:
    out = dict(src)
    for k, v in src.items():
        if isinstance(v, np.ndarray) and v.shape[0] >= n:
            out[k] = v[:n]
    out["n"] = n
    return out


@dataclass(frozen=True)
class Res:
    delta_ann: float
    delta_dd: float
    delta_rdd: float
    delta_wr_pct: float
    trend_exec: int
    trend_sig: int
    trend_only_rdd: float
    params: dict


def main():
    parser = argparse.ArgumentParser(description="DOGE Trend Bonus V1 参数搜索（离线）")
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--dd-max-inc", type=float, default=0.5)
    parser.add_argument("--wr-max-drop", type=float, default=0.8)
    parser.add_argument("--preset", choices=["small", "full"], default="small")
    parser.add_argument("--max-evals", type=int, default=0)
    args = parser.parse_args()

    coin = "DOGE"
    cfg = load_config(coin)
    sig = cfg["signal"]
    ex = cfg["exit_rules"]
    cost = float(cfg["cost_model"]["total_per_side"])

    omega_low = float(sig["omega_range"][0])
    omega_high = float(sig["omega_range"][1])
    vol_max_rev = float(sig["volume_ratio_max"])
    edge_thr = float(sig["edge_threshold"])
    use_kf = bool(sig["kappa_direction_filter"])
    use_adx_filter = bool(sig.get("adx_filter", False))
    adx_thr_sig = float(sig.get("adx_threshold", 25.0))

    atr_sl = float(ex["atr_sl_multiplier"])
    atr_period = int(ex["atr_period"])
    trail = float(ex["trailing_step"])
    max_rr = float(ex["max_rr"])
    cooldown = int(ex["cooldown_bars"])
    confirm_rev = int(ex["confirm_bars"])
    max_hold = int(ex["max_hold_bars"])
    risk_pct = float(ex["risk_pct"])

    ind0 = precompute(load_data(coin))
    btc_ind0 = precompute(load_data("BTC"))
    n = min(int(ind0["n"]), int(btc_ind0["n"]))
    ind = _slice_ind(ind0, n)
    btc_ind = _slice_ind(btc_ind0, n)
    btc_master, btc_ready = btc_master_series(btc_ind, ready_bars=200)

    atr = compute_atr_series(ind["h"], ind["lo"], ind["c"], atr_period)

    rev_r, rev_s = gen_signals(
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
        vol_max_rev,
        edge_thr,
        use_kf,
        use_adx_filter,
        adx_thr_sig,
    )
    rev_entry = rev_r + confirm_rev

    zeros_regime = np.zeros(ind["n"], dtype=np.int8)
    base_mr, base_me, base_ms, _ = apply_signal_gates(
        rev_r,
        rev_entry,
        rev_s,
        np.zeros(len(rev_r), dtype=np.int8),
        zeros_regime,
        btc_master,
        allow_reversal_in_trend_same_dir=True,
        strict_reversal_block_in_trend=False,
    )
    prs_master, _, _, _, _ = bt_v4_entrybars_trace(
        ind["h"],
        ind["lo"],
        ind["c"],
        ind["o"],
        base_mr,
        base_me,
        base_ms,
        atr_sl,
        atr_period,
        trail,
        max_rr,
        cooldown,
        max_hold,
        cost,
    )
    m_master = calc_metrics(prs_master, 4.0, risk_pct)

    results: list[Res] = []

    entry_mode = "retest"

    if args.preset == "small":
        adx_enter_set = (35.0, 40.0)
        bias_enter_set = (0.04, 0.05)
        touch_k_set = (6,)
        strict_set = (0, 1)
        break_set = (0.0005,)
        win_set = (24, 48)
        rt_set = (0.0010, 0.0015)
        rc_set = (0.0003, 0.0005)
        vmin_set = (1.0,)
        gap_set = (160,)
        barpos_set = (0.55, 0.6)
    else:
        adx_enter_set = (30.0, 35.0, 40.0)
        bias_enter_set = (0.03, 0.04, 0.05)
        touch_k_set = (6, 7)
        strict_set = (0, 1)
        break_set = (0.0005, 0.0010)
        win_set = (24, 48)
        rt_set = (0.0010, 0.0015)
        rc_set = (0.0003, 0.0005, 0.0008)
        vmin_set = (1.0, 1.2)
        gap_set = (80, 160)
        barpos_set = (0.55, 0.6)

    evals = 0
    for adx_enter in adx_enter_set:
        for bias_enter in bias_enter_set:
            for touch_k in touch_k_set:
                regime = regime_switch(
                    ind,
                    btc_master,
                    btc_ready,
                    atr,
                    adx_enter,
                    20.0,
                    0.35,
                    8,
                    touch_k,
                    bias_enter,
                    0.01,
                    0.0002,
                )

                for strict_block in strict_set:
                    for break_bps in break_set:
                        for retest_window in win_set:
                            for retest_bps in rt_set:
                                for reclaim_bps in rc_set:
                                    for vol_min in vmin_set:
                                        for gap in gap_set:
                                            for bar_pos in barpos_set:
                                                evals += 1
                                                if args.max_evals and evals > int(args.max_evals):
                                                    break
                                                if evals % 20 == 0:
                                                    print(f"... evals={evals}", flush=True)
                                                tr_r, tr_entry, tr_s = gen_trend_signals(
                                                    ind,
                                                    regime,
                                                    btc_master,
                                                    btc_ready,
                                                    entry_mode,
                                                    break_bps,
                                                    0.0005,
                                                    retest_window,
                                                    retest_bps,
                                                    reclaim_bps,
                                                    vol_min,
                                                    8.0,
                                                    gap,
                                                    1,
                                                    1,
                                                    bar_pos,
                                                )

                                                mr, me, ms, mt = merge_signals(
                                                    rev_r, rev_s, rev_entry, tr_r, tr_s, tr_entry
                                                )
                                                mr, me, ms, mt = apply_signal_gates(
                                                    mr,
                                                    me,
                                                    ms,
                                                    mt,
                                                    regime,
                                                    btc_master,
                                                    allow_reversal_in_trend_same_dir=True,
                                                    strict_reversal_block_in_trend=bool(strict_block),
                                                )

                                                prs_bonus, _, _, _, _, exec_type = bt_v4_entrybars_trace_typed(
                                                    ind["h"],
                                                    ind["lo"],
                                                    ind["c"],
                                                    ind["o"],
                                                    mr,
                                                    me,
                                                    ms,
                                                    mt,
                                                    atr_sl,
                                                    atr_period,
                                                    trail,
                                                    max_rr,
                                                    cooldown,
                                                    max_hold,
                                                    max_hold,
                                                    cost,
                                                )
                                                m_bonus = calc_metrics(prs_bonus, 4.0, risk_pct)

                                                delta_ann = float(m_bonus["ann_pct"] - m_master["ann_pct"])
                                                delta_dd = float(m_bonus["dd_pct"] - m_master["dd_pct"])
                                                delta_rdd = float(m_bonus["r_dd"] - m_master["r_dd"])
                                                delta_wr_pct = float((m_bonus["wr"] - m_master["wr"]) * 100.0)

                                                trend_exec = int(np.sum(exec_type == 1))

                                                if trend_exec == 0:
                                                    continue

                                                trend_only = prs_bonus[exec_type == 1]
                                                mt_only = calc_metrics(trend_only, 4.0, risk_pct)
                                                trend_only_rdd = float(mt_only["r_dd"]) if mt_only else -999.0

                                                if delta_dd > args.dd_max_inc + 1e-12:
                                                    continue
                                                if delta_wr_pct < -args.wr_max_drop - 1e-12:
                                                    continue

                                                results.append(
                                                    Res(
                                                        delta_ann=delta_ann,
                                                        delta_dd=delta_dd,
                                                        delta_rdd=delta_rdd,
                                                        delta_wr_pct=delta_wr_pct,
                                                        trend_exec=trend_exec,
                                                        trend_sig=int(len(tr_r)),
                                                        trend_only_rdd=trend_only_rdd,
                                                        params={
                                                            "ADX_ENTER": adx_enter,
                                                            "BIAS_ENTER": bias_enter,
                                                            "TOUCH_K": touch_k,
                                                            "STRICT_BLOCK": strict_block,
                                                            "BREAK_BPS": break_bps,
                                                            "RETEST_WINDOW": retest_window,
                                                            "RETEST_BPS": retest_bps,
                                                            "RECLAIM_BPS": reclaim_bps,
                                                            "VOL_TREND_MIN": vol_min,
                                                            "MIN_GAP_BARS": gap,
                                                            "BAR_POS_MIN": bar_pos,
                                                        },
                                                    )
                                                )
                                            if args.max_evals and evals > int(args.max_evals):
                                                break
                                        if args.max_evals and evals > int(args.max_evals):
                                            break
                                    if args.max_evals and evals > int(args.max_evals):
                                        break
                                if args.max_evals and evals > int(args.max_evals):
                                    break
                            if args.max_evals and evals > int(args.max_evals):
                                break
                        if args.max_evals and evals > int(args.max_evals):
                            break
                    if args.max_evals and evals > int(args.max_evals):
                        break
                if args.max_evals and evals > int(args.max_evals):
                    break
            if args.max_evals and evals > int(args.max_evals):
                break
        if args.max_evals and evals > int(args.max_evals):
            break

    results.sort(key=lambda x: (x.delta_ann, x.delta_rdd), reverse=True)
    print("=" * 96)
    print(
        f"DOGE Top {args.top} (筛选: ΔDD<={args.dd_max_inc:.1f}%, ΔWR>={-args.wr_max_drop:.1f}%)"
    )
    print("=" * 96)
    for i, r in enumerate(results[: args.top], start=1):
        p = r.params
        print(
            f"{i:>2}. Δann={r.delta_ann:+.2f}% Δdd={r.delta_dd:+.2f}% Δr/dd={r.delta_rdd:+.2f} Δwr={r.delta_wr_pct:+.2f}% "
            f"trend_sig={r.trend_sig} trend_exec={r.trend_exec} trend_only_rdd={r.trend_only_rdd:+.2f} "
            f"adx={p['ADX_ENTER']:.0f} bias={p['BIAS_ENTER']:.2f} touchk={p['TOUCH_K']} "
            f"strict={p['STRICT_BLOCK']} break={p['BREAK_BPS']:.4f} win={p['RETEST_WINDOW']} rt={p['RETEST_BPS']:.4f} rc={p['RECLAIM_BPS']:.4f} "
            f"vmin={p['VOL_TREND_MIN']:.1f} gap={p['MIN_GAP_BARS']} barpos={p['BAR_POS_MIN']:.2f}"
        )


if __name__ == "__main__":
    main()
