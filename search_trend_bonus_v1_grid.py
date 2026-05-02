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

COIN_MAP = {
    "BTC": ("btc02_golden.json", "btc_futures_3m_4y.parquet"),
    "BNB": ("bnb02_golden.json", "bnb_futures_3m_4y.parquet"),
    "DOGE": ("doge02_golden.json", "doge_futures_3m_4y.parquet"),
    "XRP": ("xrp02_golden.json", "xrp_futures_3m_4y.parquet"),
    "SOL": ("sol02_golden.json", "sol_futures_3m_4y.parquet"),
    "ETH": ("eth02_golden.json", "eth_futures_3m_4y.parquet"),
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
class Cand:
    coin: str
    delta_ann: float
    delta_dd: float
    delta_rdd: float
    delta_wr_pct: float
    trend_signals: int
    trend_exec: int
    params: dict


@dataclass(frozen=True)
class Prepared:
    coin: str
    ind: dict
    btc_master: np.ndarray
    btc_ready: np.ndarray
    regime: np.ndarray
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


def prepare_coin(coin: str, btc_ind0: dict, regime_params: dict) -> Prepared:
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

    return Prepared(
        coin=coin,
        ind=ind,
        btc_master=btc_master,
        btc_ready=btc_ready,
        regime=regime,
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


def eval_one(prep: Prepared, entry_params: dict, trend_max_hold: int) -> Cand:
    ind = prep.ind
    tr_r, tr_entry, tr_s = gen_trend_signals(
        ind,
        prep.regime,
        prep.btc_master,
        prep.btc_ready,
        entry_params["ENTRY_MODE"],
        entry_params["BREAK_BPS"],
        entry_params["CONFIRM_BPS"],
        entry_params["RETEST_WINDOW"],
        entry_params["RETEST_BPS"],
        entry_params["RECLAIM_BPS"],
        entry_params["VOL_TREND_MIN"],
        entry_params["VOL_TREND_MAX"],
        entry_params["MIN_GAP_BARS"],
        entry_params["TREND_DI"],
        1,
        entry_params["BAR_POS_MIN"],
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
    delta_ann = float(m_bonus["ann_pct"] - m_master["ann_pct"])
    delta_dd = float(m_bonus["dd_pct"] - m_master["dd_pct"])
    delta_rdd = float(m_bonus["r_dd"] - m_master["r_dd"])
    delta_wr_pct = float((m_bonus["wr"] - m_master["wr"]) * 100.0)
    trend_exec = int(np.sum(exec_type == 1))

    p = dict(entry_params)
    p["TREND_MAX_HOLD"] = mh_trend

    return Cand(
        coin=prep.coin,
        delta_ann=delta_ann,
        delta_dd=delta_dd,
        delta_rdd=delta_rdd,
        delta_wr_pct=delta_wr_pct,
        trend_signals=int(len(tr_r)),
        trend_exec=trend_exec,
        params=p,
    )


def main():
    parser = argparse.ArgumentParser(description="Trend Bonus V1 grid search (离线)")
    parser.add_argument("--coin", nargs="+", default=["BTC", "XRP"])
    parser.add_argument("--top", type=int, default=5)
    parser.add_argument("--dd-max-inc", type=float, default=0.0)
    parser.add_argument("--wr-max-drop", type=float, default=0.5)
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
    for break_bps in (0.0005, 0.0010):
        for retest_window in (24, 48):
            for retest_bps in (0.0010, 0.0015):
                for reclaim_bps in (0.0004, 0.0006, 0.0008):
                    for vol_min in (1.0, 1.2):
                        for gap in (80, 160):
                            for bar_pos in (0.6, 0.7):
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
        cands_all: list[Cand] = []
        prep = prepare_coin(coin, btc_ind0, regime_params)
        for ep in grid:
            cands_all.append(eval_one(prep, ep, trend_max_hold=480))

        cands_all.sort(key=lambda x: x.delta_ann, reverse=True)
        ok = [
            x
            for x in cands_all
            if x.delta_dd <= args.dd_max_inc + 1e-12 and x.delta_wr_pct >= -args.wr_max_drop - 1e-12
        ]
        ok.sort(key=lambda x: x.delta_ann, reverse=True)

        print("=" * 88)
        print(f"{coin} Top {args.top} (筛选: ΔDD<={args.dd_max_inc:.1f}%, ΔWR>={-args.wr_max_drop:.1f}%)")
        print("=" * 88)
        src = ok if len(ok) > 0 else cands_all
        for i, c in enumerate(src[: args.top], start=1):
            p = c.params
            print(
                f"{i:>2}. Δann={c.delta_ann:+.2f}% Δdd={c.delta_dd:+.2f}% Δr/dd={c.delta_rdd:+.2f} Δwr={c.delta_wr_pct:+.2f}% "
                f"trend_sig={c.trend_signals} trend_exec={c.trend_exec} "
                f"break={p['BREAK_BPS']:.4f} win={p['RETEST_WINDOW']} rt={p['RETEST_BPS']:.4f} rc={p['RECLAIM_BPS']:.4f} "
                f"vmin={p['VOL_TREND_MIN']:.1f} gap={p['MIN_GAP_BARS']} barpos={p['BAR_POS_MIN']:.1f}"
            )


if __name__ == "__main__":
    main()
