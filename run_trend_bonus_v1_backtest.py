#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import polars as pl

from engine.backtest import apply_signal_gates, bt_v4_entrybars_trace, bt_v4_entrybars_trace_typed, bt_v4_entrybars_trace_typed_regime_exit, btc_master_series, calc_metrics, compute_atr_series, gen_signals, gen_trend_signals, merge_signals, precompute, regime_switch

ROOT = Path(__file__).resolve().parent

COIN_MAP = {
    "BTC": ("btc02_golden.json", "btc_futures_3m_4y.parquet"),
    "BNB": ("bnb02_golden.json", "bnb_futures_3m_4y.parquet"),
    "DOGE": ("doge02_golden.json", "doge_futures_3m_4y.parquet"),
    "XRP": ("xrp02_golden.json", "xrp_futures_3m_4y.parquet"),
    "SOL": ("sol02_golden.json", "sol_futures_3m_4y.parquet"),
    "ETH": ("eth02_golden.json", "eth_futures_3m_4y.parquet"),
    "LINK": ("link02_golden.json", "link_futures_3m_4y.parquet"),
}


def load_config(coin: str) -> dict:
    cfg_file = ROOT / "config" / "strategies" / COIN_MAP[coin][0]
    with open(cfg_file, "r", encoding="utf-8") as f:
        return json.load(f)


def load_data(coin: str) -> pl.DataFrame:
    data_file = ROOT / "data" / COIN_MAP[coin][1]
    return pl.read_parquet(data_file)


def _metrics_or_none(prs: np.ndarray, risk_pct: float) -> dict | None:
    if len(prs) == 0:
        return None
    return calc_metrics(prs, 4.0, risk_pct)


def _signal_type_map(rows: np.ndarray, entry: np.ndarray, sides: np.ndarray, stype: np.ndarray) -> dict[tuple[int, int, int], int]:
    out: dict[tuple[int, int, int], int] = {}
    for sb, eb, sd, tp in zip(rows.tolist(), entry.tolist(), sides.tolist(), stype.tolist()):
        out[(int(sb), int(eb), int(sd))] = int(tp)
    return out


def load_draft_profiles(path_str: str | None) -> dict:
    if not path_str:
        return {}
    p = Path(path_str)
    if not p.is_absolute():
        p = ROOT / p
    with open(p, "r", encoding="utf-8") as f:
        payload = json.load(f)
    if not isinstance(payload, dict):
        raise ValueError("draft profile file must contain a JSON object")
    profiles = payload.get("profiles", {})
    if not isinstance(profiles, dict):
        raise ValueError("draft profile file must contain an object field 'profiles'")
    return profiles


def apply_draft_profile_overrides(params: dict, draft_profiles: dict, coin: str) -> dict:
    prof = draft_profiles.get(coin)
    if not isinstance(prof, dict):
        return dict(params)

    out = dict(params)
    out["DRAFT_PROFILE_STATUS"] = str(prof.get("status", ""))
    out["DRAFT_TREND_BONUS_ENABLED"] = 1 if bool(prof.get("trend_bonus_enabled", False)) else 0

    entry_mode = prof.get("entry_mode")
    if isinstance(entry_mode, str) and entry_mode in {"confirm", "retest", "pullback"}:
        out["ENTRY_MODE"] = entry_mode

    strict_rev_block = prof.get("strict_rev_block")
    if strict_rev_block is not None:
        out["STRICT_REV_BLOCK"] = 1 if bool(strict_rev_block) else 0

    rev_fail_mode = prof.get("rev_fail_mode")
    if isinstance(rev_fail_mode, str):
        out["REV_FAIL_MODE"] = 1 if rev_fail_mode == "safe" else 0

    prof_params = prof.get("params", {})
    if not isinstance(prof_params, dict):
        return out

    key_map = {
        "adx_enter": "ADX_ENTER",
        "touch_k": "TOUCH_K",
        "bias_enter": "BIAS_ENTER",
        "break_bps": "BREAK_BPS",
        "confirm_bps": "CONFIRM_BPS",
        "retest_window": "RETEST_WINDOW",
        "retest_bps": "RETEST_BPS",
        "reclaim_bps": "RECLAIM_BPS",
        "vol_trend_min": "VOL_TREND_MIN",
        "vol_trend_max": "VOL_TREND_MAX",
        "min_gap_bars": "MIN_GAP_BARS",
        "trend_di": "TREND_DI",
        "bar_pos_min": "BAR_POS_MIN",
        "trend_max_hold": "TREND_MAX_HOLD",
        "rev_fail_bars": "REV_FAIL_BARS",
        "rev_fail_atr": "REV_FAIL_ATR",
        "rev_fail_on_flip": "REV_FAIL_ON_FLIP",
        "rev_fail_needs_trend": "REV_FAIL_NEEDS_TREND",
    }
    for src_key, dst_key in key_map.items():
        if src_key in prof_params:
            out[dst_key] = prof_params[src_key]
    return out


def run_coin(coin: str, params: dict, tail_bars: int) -> dict:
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

    df = load_data(coin)
    btc_df = load_data("BTC")
    tb = int(tail_bars)
    if tb > 0:
        df = df.tail(tb)
        btc_df = btc_df.tail(tb)

    ind0 = precompute(df)
    btc_ind0 = precompute(btc_df)

    def _slice_ind(src: dict, n: int) -> dict:
        out = dict(src)
        for k, v in src.items():
            if isinstance(v, np.ndarray) and v.shape[0] >= n:
                out[k] = v[:n]
        out["n"] = n
        return out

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
        params["ADX_ENTER"],
        params["ADX_EXIT"],
        params["TOUCH_EPS"],
        params["TOUCH_M"],
        params["TOUCH_K"],
        params["BIAS_ENTER"],
        params["BIAS_EXIT"],
        params["SLOPE_THR"],
    )

    rev_r, rev_s = gen_signals(
        ind["omega"], ind["is_event"], ind["vol_ratio"], ind["h_max_4h"], ind["l_min_4h"],
        ind["kappa_mom5"], ind["c"], ind["adx"], ind["pdi"], ind["mdi"],
        omega_low, omega_high, vol_max_rev, edge_thr, use_kf, use_adx_filter, adx_thr_sig,
    )
    rev_entry = rev_r + confirm_rev

    zeros_regime = np.zeros(ind["n"], dtype=np.int8)
    base_mr, base_me, base_ms, _ = apply_signal_gates(
        rev_r, rev_entry, rev_s, np.zeros(len(rev_r), dtype=np.int8),
        zeros_regime,
        btc_master,
        allow_reversal_in_trend_same_dir=True,
        strict_reversal_block_in_trend=bool(params["STRICT_REV_BLOCK"]),
    )

    tr_r, tr_entry, tr_s = gen_trend_signals(
        ind,
        regime,
        btc_master,
        btc_ready,
        params["ENTRY_MODE"],
        params["BREAK_BPS"],
        params["CONFIRM_BPS"],
        params["RETEST_WINDOW"],
        params["RETEST_BPS"],
        params["RECLAIM_BPS"],
        params["VOL_TREND_MIN"],
        params["VOL_TREND_MAX"],
        params["MIN_GAP_BARS"],
        params["TREND_DI"],
        params["BAR_POS_MIN"],
    )

    mr, me, ms, mt = merge_signals(rev_r, rev_s, rev_entry, tr_r, tr_s, tr_entry)
    mr, me, ms, mt = apply_signal_gates(
        mr, me, ms, mt,
        regime,
        btc_master,
        allow_reversal_in_trend_same_dir=True,
        strict_reversal_block_in_trend=bool(params["STRICT_REV_BLOCK"]),
    )

    mh_trend = int(params["TREND_MAX_HOLD"])
    if mh_trend <= 0 or mh_trend > max_hold:
        mh_trend = max_hold

    if params["REV_FAIL_BARS"] > 0 or params["REV_FAIL_ON_FLIP"] or params["REV_FAIL_ATR"] > 0 or params["REV_FAIL_R"] > 0:
        prs_bonus, bonus_sig_r, bonus_entry_r, _, bonus_side, bonus_type = bt_v4_entrybars_trace_typed_regime_exit(
            ind["h"], ind["lo"], ind["c"], ind["o"],
            mr, me, ms, mt,
            atr_sl, atr_period, trail, max_rr, cooldown, max_hold, mh_trend, cost,
            regime, btc_master,
            params["REV_FAIL_BARS"], params["REV_FAIL_R"], params["REV_FAIL_ATR"], int(params["REV_FAIL_ON_FLIP"]), int(params["REV_FAIL_NEEDS_TREND"]), int(params["REV_FAIL_MODE"]),
        )
    else:
        prs_bonus, bonus_sig_r, bonus_entry_r, _, bonus_side, bonus_type = bt_v4_entrybars_trace_typed(
            ind["h"], ind["lo"], ind["c"], ind["o"],
            mr, me, ms, mt,
            atr_sl, atr_period, trail, max_rr, cooldown, max_hold, mh_trend, cost,
        )
    m_bonus = calc_metrics(prs_bonus, 4.0, risk_pct)

    prs_master, master_sig_r, master_entry_r, _, master_side = bt_v4_entrybars_trace(
        ind["h"], ind["lo"], ind["c"], ind["o"],
        base_mr, base_me, base_ms,
        atr_sl, atr_period, trail, max_rr, cooldown, max_hold, cost,
    )
    m_master = calc_metrics(prs_master, 4.0, risk_pct)

    prs_base, base_sig_r, base_entry_r, _, base_side = bt_v4_entrybars_trace(
        ind["h"], ind["lo"], ind["c"], ind["o"],
        rev_r, rev_entry, rev_s,
        atr_sl, atr_period, trail, max_rr, cooldown, max_hold, cost,
    )
    m_base = calc_metrics(prs_base, 4.0, risk_pct)

    bonus_regime_mask = np.array([regime[int(sb)] != 0 for sb in bonus_sig_r], dtype=np.bool_)
    base_regime_mask = np.array([regime[int(sb)] != 0 for sb in base_sig_r], dtype=np.bool_)
    master_regime_mask = np.array([regime[int(sb)] != 0 for sb in master_sig_r], dtype=np.bool_)

    bonus_trend_mask = np.array([int(x) == 1 for x in bonus_type.tolist()], dtype=np.bool_)

    bonus_trend_metrics = _metrics_or_none(prs_bonus[bonus_trend_mask], risk_pct)
    bonus_slice_metrics = _metrics_or_none(prs_bonus[bonus_regime_mask], risk_pct)
    base_slice_metrics = _metrics_or_none(prs_base[base_regime_mask], risk_pct)
    master_slice_metrics = _metrics_or_none(prs_master[master_regime_mask], risk_pct)

    return {
        "coin": coin,
        "base": m_base,
        "master": m_master,
        "bonus": m_bonus,
        "base_trend_slice": base_slice_metrics,
        "master_trend_slice": master_slice_metrics,
        "bonus_trend_slice": bonus_slice_metrics,
        "bonus_trend_only": bonus_trend_metrics,
        "counts": {
            "rev_signals": int(len(rev_r)),
            "trend_signals": int(len(tr_r)),
            "merged_signals": int(len(mr)),
            "regime_trend_long": int(np.sum(regime == 1)),
            "regime_trend_short": int(np.sum(regime == -1)),
            "base_slice_trades": int(np.sum(base_regime_mask)),
            "master_slice_trades": int(np.sum(master_regime_mask)),
            "bonus_slice_trades": int(np.sum(bonus_regime_mask)),
            "bonus_trend_executed": int(np.sum(bonus_trend_mask)),
        },
        "draft_profile_status": str(params.get("DRAFT_PROFILE_STATUS", "")),
        "draft_trend_bonus_enabled": bool(params.get("DRAFT_TREND_BONUS_ENABLED", 1)),
    }


def main():
    parser = argparse.ArgumentParser(description="Trend Bonus V1 离线回测 (不接live)")
    parser.add_argument("--coin", nargs="+", help="指定币种 (默认 BTC BNB DOGE XRP)")
    parser.add_argument("--draft-profile-file", type=str, default="", help="离线草案 profile JSON 路径，仅用于非生产文件")
    parser.add_argument("--profile", choices=["none", "btc_xrp", "doge"], default="none")
    parser.add_argument("--tail-bars", type=int, default=0, help="仅回测最后 N 根 3m K（用于快速离线验证，0=全量）")
    parser.add_argument("--out-json", type=str, default="", help="将本次运行结果写入 JSON（便于长任务离线抓取结果）")
    parser.add_argument("--entry-mode", choices=["confirm", "retest", "pullback"], default="confirm")
    parser.add_argument("--adx-enter", type=float, default=25.0)
    parser.add_argument("--adx-exit", type=float, default=20.0)
    parser.add_argument("--touch-eps", type=float, default=0.35)
    parser.add_argument("--touch-m", type=int, default=8)
    parser.add_argument("--touch-k", type=int, default=5)
    parser.add_argument("--bias-enter", type=float, default=0.02)
    parser.add_argument("--bias-exit", type=float, default=0.01)
    parser.add_argument("--break-bps", type=float, default=0.0010)
    parser.add_argument("--confirm-bps", type=float, default=0.0005)
    parser.add_argument("--retest-window", type=int, default=24)
    parser.add_argument("--retest-bps", type=float, default=0.0010)
    parser.add_argument("--reclaim-bps", type=float, default=0.0003)
    parser.add_argument("--vol-trend-min", type=float, default=1.0)
    parser.add_argument("--vol-trend-max", type=float, default=4.0)
    parser.add_argument("--min-gap-bars", type=int, default=0)
    parser.add_argument("--trend-di", type=int, choices=[0, 1], default=1)
    parser.add_argument("--bar-pos-min", type=float, default=0.6)
    parser.add_argument("--trend-max-hold", type=int, default=480)
    parser.add_argument("--rev-fail-bars", type=int, default=0)
    parser.add_argument("--rev-fail-r", type=float, default=0.0)
    parser.add_argument("--rev-fail-atr", type=float, default=0.0)
    parser.add_argument("--rev-fail-on-flip", type=int, choices=[0, 1], default=0)
    parser.add_argument("--rev-fail-needs-trend", type=int, choices=[0, 1], default=1)
    parser.add_argument("--rev-fail-mode", choices=["legacy", "safe"], default="safe")
    parser.add_argument("--strict-rev-block", type=int, choices=[0, 1], default=0)
    parser.add_argument("--slope-thr", type=float, default=0.0002)
    args = parser.parse_args()

    if args.profile == "btc_xrp":
        args.entry_mode = "pullback"
        args.confirm_bps = 0.0003
        args.retest_bps = 0.0002
        args.reclaim_bps = 0.0004
        args.vol_trend_min = 0.8
        args.vol_trend_max = 8.0
        args.min_gap_bars = 80
        args.trend_di = 1
        args.bar_pos_min = 0.55
        args.trend_max_hold = 2160
        args.break_bps = 0.0
        args.strict_rev_block = 1
        args.rev_fail_mode = "safe"
        args.rev_fail_bars = 3
        args.rev_fail_on_flip = 1
        args.rev_fail_needs_trend = 1
        args.rev_fail_atr = 0.2
        args.rev_fail_r = 0.0
    elif args.profile == "doge":
        args.entry_mode = "retest"
        args.break_bps = 0.0005
        args.adx_enter = 35.0
        args.bias_enter = 0.04
        args.touch_k = 6
        args.retest_window = 24
        args.retest_bps = 0.0015
        args.reclaim_bps = 0.0003
        args.vol_trend_min = 1.0
        args.vol_trend_max = 8.0
        args.min_gap_bars = 160
        args.trend_di = 1
        args.bar_pos_min = 0.55
        args.trend_max_hold = 2160
        args.strict_rev_block = 1
        args.rev_fail_mode = "safe"
        args.rev_fail_bars = 0
        args.rev_fail_on_flip = 0
        args.rev_fail_needs_trend = 1
        args.rev_fail_atr = 0.0
        args.rev_fail_r = 0.0

    params = {
        "ENTRY_MODE": str(args.entry_mode),
        "ADX_ENTER": float(args.adx_enter),
        "ADX_EXIT": float(args.adx_exit),
        "TOUCH_EPS": float(args.touch_eps),
        "TOUCH_M": int(args.touch_m),
        "TOUCH_K": int(args.touch_k),
        "BIAS_ENTER": float(args.bias_enter),
        "BIAS_EXIT": float(args.bias_exit),
        "BREAK_BPS": float(args.break_bps),
        "CONFIRM_BPS": float(args.confirm_bps),
        "RETEST_WINDOW": int(args.retest_window),
        "RETEST_BPS": float(args.retest_bps),
        "RECLAIM_BPS": float(args.reclaim_bps),
        "VOL_TREND_MIN": float(args.vol_trend_min),
        "VOL_TREND_MAX": float(args.vol_trend_max),
        "MIN_GAP_BARS": int(args.min_gap_bars),
        "TREND_DI": int(args.trend_di),
        "BAR_POS_MIN": float(args.bar_pos_min),
        "TREND_MAX_HOLD": int(args.trend_max_hold),
        "REV_FAIL_BARS": int(args.rev_fail_bars),
        "REV_FAIL_R": float(args.rev_fail_r),
        "REV_FAIL_ATR": float(args.rev_fail_atr),
        "REV_FAIL_ON_FLIP": int(args.rev_fail_on_flip),
        "REV_FAIL_NEEDS_TREND": int(args.rev_fail_needs_trend),
        "REV_FAIL_MODE": 1 if str(args.rev_fail_mode) == "safe" else 0,
        "STRICT_REV_BLOCK": int(args.strict_rev_block),
        "SLOPE_THR": float(args.slope_thr),
    }

    draft_profiles = load_draft_profiles(args.draft_profile_file)

    coins = args.coin or ["BTC", "BNB", "DOGE", "XRP"]
    out_rows: list[dict] = []
    for coin in coins:
        coin_params = apply_draft_profile_overrides(params, draft_profiles, coin)
        if int(coin_params.get("DRAFT_TREND_BONUS_ENABLED", 1)) == 0:
            print("=" * 72)
            print(f"{coin} Trend Bonus V1 (离线, skipped by draft profile)")
            print("=" * 72)
            print(f"[DRAFT] status={coin_params.get('DRAFT_PROFILE_STATUS', '')} trend_bonus_enabled=0")
            out_rows.append(
                {
                    "coin": coin,
                    "skipped": True,
                    "draft_profile_status": str(coin_params.get("DRAFT_PROFILE_STATUS", "")),
                    "draft_trend_bonus_enabled": False,
                }
            )
            continue
        tail_bars = int(args.tail_bars)
        if tail_bars < 0:
            tail_bars = 0
        r = run_coin(coin, coin_params, tail_bars)
        out_rows.append(r)
        b0 = r["base"]
        bm = r["master"]
        b1 = r["bonus"]
        s0 = r["base_trend_slice"]
        sm = r["master_trend_slice"]
        s1 = r["bonus_trend_slice"]
        t1 = r["bonus_trend_only"]
        c = r["counts"]
        print("=" * 72)
        print(f"{coin} Trend Bonus V1 (离线, mode={coin_params['ENTRY_MODE']})")
        print("=" * 72)
        if r.get("draft_profile_status"):
            print(f"[DRAFT] status={r['draft_profile_status']} trend_bonus_enabled={1 if r['draft_trend_bonus_enabled'] else 0}")
        print(f"[Signals] rev={c['rev_signals']} trend={c['trend_signals']} merged={c['merged_signals']}")
        print(f"[Regime] trend_long_bars={c['regime_trend_long']} trend_short_bars={c['regime_trend_short']} base_slice_trades={c['base_slice_trades']} master_slice_trades={c['master_slice_trades']} bonus_slice_trades={c['bonus_slice_trades']} trend_exec={c['bonus_trend_executed']}")
        print(f"[BASE ] ann={b0['ann_pct']:.1f}% dd={b0['dd_pct']:.1f}% r/dd={b0['r_dd']:.2f} wr={b0['wr']*100:.1f}% trades/yr={b0['n_yr']:.1f}")
        print(f"[MASTR] ann={bm['ann_pct']:.1f}% dd={bm['dd_pct']:.1f}% r/dd={bm['r_dd']:.2f} wr={bm['wr']*100:.1f}% trades/yr={bm['n_yr']:.1f}")
        print(f"[BONUS] ann={b1['ann_pct']:.1f}% dd={b1['dd_pct']:.1f}% r/dd={b1['r_dd']:.2f} wr={b1['wr']*100:.1f}% trades/yr={b1['n_yr']:.1f}")
        print(f"[DIFF ] ann={b1['ann_pct']-b0['ann_pct']:+.1f}% dd={b1['dd_pct']-b0['dd_pct']:+.1f}% r/dd={b1['r_dd']-b0['r_dd']:+.2f} wr={(b1['wr']-b0['wr'])*100:+.1f}%")
        print(f"[ΔM→B] ann={b1['ann_pct']-bm['ann_pct']:+.1f}% dd={b1['dd_pct']-bm['dd_pct']:+.1f}% r/dd={b1['r_dd']-bm['r_dd']:+.2f} wr={(b1['wr']-bm['wr'])*100:+.1f}%")
        if s0:
            print(f"[SLICE-BASE ] ann={s0['ann_pct']:.1f}% dd={s0['dd_pct']:.1f}% r/dd={s0['r_dd']:.2f} wr={s0['wr']*100:.1f}% trades={s0['n_trades']}")
        else:
            print("[SLICE-BASE ] no trades")
        if sm:
            print(f"[SLICE-MASTR] ann={sm['ann_pct']:.1f}% dd={sm['dd_pct']:.1f}% r/dd={sm['r_dd']:.2f} wr={sm['wr']*100:.1f}% trades={sm['n_trades']}")
        else:
            print("[SLICE-MASTR] no trades")
        if s1:
            print(f"[SLICE-BONUS] ann={s1['ann_pct']:.1f}% dd={s1['dd_pct']:.1f}% r/dd={s1['r_dd']:.2f} wr={s1['wr']*100:.1f}% trades={s1['n_trades']}")
        else:
            print("[SLICE-BONUS] no trades")
        if t1:
            print(f"[TREND-ONLY ] ann={t1['ann_pct']:.1f}% dd={t1['dd_pct']:.1f}% r/dd={t1['r_dd']:.2f} wr={t1['wr']*100:.1f}% trades={t1['n_trades']}")
        else:
            print("[TREND-ONLY ] no trades")

    out_path_str = str(args.out_json or "").strip()
    if out_path_str:
        out_path = Path(out_path_str)
        if not out_path.is_absolute():
            out_path = ROOT / out_path
        payload = {
            "meta": {
                "scope": "offline_only",
                "draft_profile_file": str(args.draft_profile_file),
                "profile": str(args.profile),
                "tail_bars": int(args.tail_bars),
            },
            "results": out_rows,
        }
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
