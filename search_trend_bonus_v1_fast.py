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
    bt_v4_entrybars_trace_atr,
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

COIN_MAP = {
    "BTC": ("btc02_golden.json", "btc_futures_3m_4y.parquet"),
    "BNB": ("bnb02_golden.json", "bnb_futures_3m_4y.parquet"),
    "DOGE": ("doge02_golden.json", "doge_futures_3m_4y.parquet"),
    "XRP": ("xrp02_golden.json", "xrp_futures_3m_4y.parquet"),
}


def load_config(coin: str) -> dict:
    cfg_file = ROOT / "config" / "strategies" / COIN_MAP[coin][0]
    with open(cfg_file, "r", encoding="utf-8") as f:
        return json.load(f)


def load_data(coin: str) -> pl.DataFrame:
    data_file = ROOT / "data" / COIN_MAP[coin][1]
    return pl.read_parquet(data_file)


def _slice_ind(src: dict, n: int) -> dict:
    out = dict(src)
    for k, v in src.items():
        if isinstance(v, np.ndarray) and v.shape[0] >= n:
            out[k] = v[:n]
    out["n"] = n
    return out


@dataclass(frozen=True)
class Prep:
    coin: str
    cfg: dict
    ind: dict
    btc_master: np.ndarray
    btc_ready: np.ndarray
    regime: np.ndarray
    atr: np.ndarray
    rev_r: np.ndarray
    rev_s: np.ndarray
    rev_entry: np.ndarray
    master_metrics: dict
    atr_sl: float
    atr_period: int
    trail: float
    max_rr: float
    cooldown: int
    max_hold: int
    cost: float
    risk_pct: float


def prepare_coin(coin: str, btc_ind0: dict, regime_params: dict) -> Prep:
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
    n = min(int(ind0["n"]), int(btc_ind0["n"]))
    ind = _slice_ind(ind0, n)
    btc_ind = _slice_ind(btc_ind0, n)
    btc_master, btc_ready = btc_master_series(btc_ind, ready_bars=200)

    atr = compute_atr_series(ind["h"], ind["lo"], ind["c"], atr_period)
    regime = regime_switch(
        ind,
        btc_master,
        btc_ready,
        atr,
        regime_params["ADX_ENTER"],
        regime_params["ADX_EXIT"],
        regime_params["TOUCH_EPS"],
        regime_params["TOUCH_M"],
        regime_params["TOUCH_K"],
        regime_params["BIAS_ENTER"],
        regime_params["BIAS_EXIT"],
        regime_params["SLOPE_THR"],
    )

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

    return Prep(
        coin=coin,
        cfg=cfg,
        ind=ind,
        btc_master=btc_master,
        btc_ready=btc_ready,
        regime=regime,
        atr=atr,
        rev_r=rev_r,
        rev_s=rev_s,
        rev_entry=rev_entry,
        master_metrics=m_master,
        atr_sl=atr_sl,
        atr_period=atr_period,
        trail=trail,
        max_rr=max_rr,
        cooldown=cooldown,
        max_hold=max_hold,
        cost=cost,
        risk_pct=risk_pct,
    )


@dataclass(frozen=True)
class Row:
    trend_only_rdd: float
    trend_only_ann: float
    trend_only_dd: float
    trend_exec: int
    params: dict


def trend_only_score(prep: Prep, ep: dict, trend_max_hold: int) -> Row:
    ind = prep.ind
    tr_r, tr_entry, tr_s = gen_trend_signals(
        ind,
        prep.regime,
        prep.btc_master,
        prep.btc_ready,
        ep["ENTRY_MODE"],
        ep["BREAK_BPS"],
        ep["CONFIRM_BPS"],
        ep["RETEST_WINDOW"],
        ep["RETEST_BPS"],
        ep["RECLAIM_BPS"],
        ep["VOL_TREND_MIN"],
        ep["VOL_TREND_MAX"],
        ep["MIN_GAP_BARS"],
        ep["TREND_DI"],
        1,
        ep["BAR_POS_MIN"],
    )
    if len(tr_r) == 0:
        return Row(-1e9, -1e9, 1e9, 0, ep)

    mh = int(trend_max_hold)
    if mh <= 0 or mh > prep.max_hold:
        mh = prep.max_hold

    prs, _, _, _, _ = bt_v4_entrybars_trace_atr(
        ind["h"],
        ind["lo"],
        ind["c"],
        ind["o"],
        prep.atr,
        tr_r,
        tr_entry,
        tr_s,
        prep.atr_sl,
        prep.trail,
        prep.max_rr,
        prep.cooldown,
        mh,
        prep.cost,
    )
    m = calc_metrics(prs, 4.0, prep.risk_pct)
    return Row(float(m["r_dd"]), float(m["ann_pct"]), float(m["dd_pct"]), int(len(prs)), ep)


def full_delta(prep: Prep, ep: dict, trend_max_hold: int) -> tuple[float, float, float, float, int, int]:
    ind = prep.ind
    tr_r, tr_entry, tr_s = gen_trend_signals(
        ind,
        prep.regime,
        prep.btc_master,
        prep.btc_ready,
        ep["ENTRY_MODE"],
        ep["BREAK_BPS"],
        ep["CONFIRM_BPS"],
        ep["RETEST_WINDOW"],
        ep["RETEST_BPS"],
        ep["RECLAIM_BPS"],
        ep["VOL_TREND_MIN"],
        ep["VOL_TREND_MAX"],
        ep["MIN_GAP_BARS"],
        ep["TREND_DI"],
        1,
        ep["BAR_POS_MIN"],
    )

    mr, me, ms, mt = merge_signals(prep.rev_r, prep.rev_s, prep.rev_entry, tr_r, tr_s, tr_entry)
    mr, me, ms, mt = apply_signal_gates(
        mr,
        me,
        ms,
        mt,
        prep.regime,
        prep.btc_master,
        allow_reversal_in_trend_same_dir=True,
    )

    mh_trend = int(trend_max_hold)
    if mh_trend <= 0 or mh_trend > prep.max_hold:
        mh_trend = prep.max_hold

    prs_bonus, _, _, _, _, exec_type = bt_v4_entrybars_trace_typed(
        ind["h"],
        ind["lo"],
        ind["c"],
        ind["o"],
        mr,
        me,
        ms,
        mt,
        prep.atr_sl,
        prep.atr_period,
        prep.trail,
        prep.max_rr,
        prep.cooldown,
        prep.max_hold,
        mh_trend,
        prep.cost,
    )
    m_bonus = calc_metrics(prs_bonus, 4.0, prep.risk_pct)
    m_master = prep.master_metrics
    d_ann = float(m_bonus["ann_pct"] - m_master["ann_pct"])
    d_dd = float(m_bonus["dd_pct"] - m_master["dd_pct"])
    d_rdd = float(m_bonus["r_dd"] - m_master["r_dd"])
    d_wr = float((m_bonus["wr"] - m_master["wr"]) * 100.0)
    trend_exec = int(np.sum(exec_type == 1))
    return d_ann, d_dd, d_rdd, d_wr, int(len(tr_r)), trend_exec


def main():
    parser = argparse.ArgumentParser(description="Trend Bonus V1 快速筛选：先筛 trend-only，再算 full delta")
    parser.add_argument("--coin", nargs="+", default=["BTC", "XRP"])
    parser.add_argument("--top", type=int, default=5)
    parser.add_argument("--candidates", type=int, default=12)
    parser.add_argument("--preset", choices=["small", "full"], default="small")
    args = parser.parse_args()

    regime_params = {
        "ADX_ENTER": 25.0,
        "ADX_EXIT": 20.0,
        "TOUCH_EPS": 0.35,
        "TOUCH_M": 8,
        "TOUCH_K": 5,
        "BIAS_ENTER": 0.02,
        "BIAS_EXIT": 0.01,
        "SLOPE_THR": 0.0002,
    }

    grid = []
    if args.preset == "small":
        break_set = (0.0010,)
        win_set = (24, 48)
        rt_set = (0.0015,)
        rc_set = (0.0006, 0.0008)
        vmin_set = (1.0, 1.2)
        gap_set = (160,)
        barpos_set = (0.7,)
    else:
        break_set = (0.0005, 0.0010)
        win_set = (24, 48)
        rt_set = (0.0010, 0.0015)
        rc_set = (0.0004, 0.0006, 0.0008)
        vmin_set = (1.0, 1.2)
        gap_set = (80, 160)
        barpos_set = (0.6, 0.7)

    for break_bps in break_set:
        for retest_window in win_set:
            for retest_bps in rt_set:
                for reclaim_bps in rc_set:
                    for vol_min in vmin_set:
                        for gap in gap_set:
                            for bar_pos in barpos_set:
                                grid.append(
                                    {
                                        "ENTRY_MODE": "retest",
                                        "BREAK_BPS": float(break_bps),
                                        "CONFIRM_BPS": 0.0005,
                                        "RETEST_WINDOW": int(retest_window),
                                        "RETEST_BPS": float(retest_bps),
                                        "RECLAIM_BPS": float(reclaim_bps),
                                        "VOL_TREND_MIN": float(vol_min),
                                        "VOL_TREND_MAX": 8.0,
                                        "MIN_GAP_BARS": int(gap),
                                        "TREND_DI": 1,
                                        "BAR_POS_MIN": float(bar_pos),
                                    }
                                )

    btc_ind0 = precompute(load_data("BTC"))

    for coin in args.coin:
        prep = prepare_coin(coin, btc_ind0, regime_params)
        scored: list[Row] = []
        for ep in grid:
            scored.append(trend_only_score(prep, ep, trend_max_hold=480))
        scored.sort(key=lambda x: (x.trend_only_rdd, x.trend_only_ann), reverse=True)

        print("=" * 88)
        print(f"{coin} trend-only top {args.top} (候选={args.candidates})")
        print("=" * 88)
        for i, r in enumerate(scored[: args.top], start=1):
            p = r.params
            print(
                f"{i:>2}. trend_only ann={r.trend_only_ann:.1f}% dd={r.trend_only_dd:.1f}% r/dd={r.trend_only_rdd:.2f} exec={r.trend_exec} "
                f"break={p['BREAK_BPS']:.4f} win={p['RETEST_WINDOW']} rt={p['RETEST_BPS']:.4f} rc={p['RECLAIM_BPS']:.4f} "
                f"vmin={p['VOL_TREND_MIN']:.1f} gap={p['MIN_GAP_BARS']} barpos={p['BAR_POS_MIN']:.1f}"
            )

        print("-" * 88)
        print(f"{coin} full-delta top {args.top} (从候选里精算 ΔM→B)")
        print("-" * 88)
        best_full = []
        for r in scored[: max(1, int(args.candidates))]:
            d_ann, d_dd, d_rdd, d_wr, t_sig, t_exec = full_delta(prep, r.params, trend_max_hold=480)
            best_full.append((d_ann, d_dd, d_rdd, d_wr, t_sig, t_exec, r.params))
        best_full.sort(key=lambda x: x[0], reverse=True)
        for i, (d_ann, d_dd, d_rdd, d_wr, t_sig, t_exec, p) in enumerate(best_full[: args.top], start=1):
            print(
                f"{i:>2}. Δann={d_ann:+.2f}% Δdd={d_dd:+.2f}% Δr/dd={d_rdd:+.2f} Δwr={d_wr:+.2f}% "
                f"trend_sig={t_sig} trend_exec={t_exec} "
                f"break={p['BREAK_BPS']:.4f} win={p['RETEST_WINDOW']} rt={p['RETEST_BPS']:.4f} rc={p['RECLAIM_BPS']:.4f} "
                f"vmin={p['VOL_TREND_MIN']:.1f} gap={p['MIN_GAP_BARS']} barpos={p['BAR_POS_MIN']:.1f}"
            )


if __name__ == "__main__":
    main()
