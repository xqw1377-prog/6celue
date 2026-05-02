#!/usr/bin/env python3
"""
V5 Backtest Runner - supports Decision Chain switch
=========================================

Usage:
    python run_v5_dc.py --coin BTC           # run default (old chain)
    python run_v5_dc.py --coin BTC --dc    # run decision chain v1
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import polars as pl

from engine.backtest import bt_v4, gen_signals, gen_edge_touch_signals, filter_signals_post_vpe, precompute, calc_metrics, vpe_filter_signals
from engine.decision_chain import run_decision_chain, VPEThresholds
from fetch_coin_data import sync_backtest_data

ROOT = Path(__file__).resolve().parent

DC_V1_PARAMS = {}
try:
    test_params_file = ROOT / "dc_test_params.json"
    if test_params_file.exists():
        with open(test_params_file, "r", encoding="utf-8") as f:
            DC_V1_PARAMS = json.load(f)
    else:
        with open(ROOT / "dc_v1_params.json", "r", encoding="utf-8") as f:
            DC_V1_PARAMS = json.load(f)
except Exception as e:
    print(f"[WARN] Failed to load DC params: {e}")
    pass

COIN_MAP = {
    "BTC":  ("btc02_golden.json",  "btc_futures_3m_4y.parquet"),
    "ETH":  ("eth02_golden.json",  "eth_futures_3m_4y.parquet"),
    "SOL":  ("sol02_golden.json",  "sol_futures_3m_4y.parquet"),
    "BNB":  ("bnb02_golden.json",  "bnb_futures_3m_4y.parquet"),
    "DOGE": ("doge02_golden.json", "doge_futures_3m_4y.parquet"),
    "XRP":  ("xrp02_golden.json",  "xrp_futures_3m_4y.parquet"),
    "ADA":  ("ada02_golden.json",  "ada_futures_3m_4y.parquet"),
    "LINK": ("link02_golden.json", "link_futures_3m_4y.parquet"),
    "LTC":  ("ltc02_golden.json",  "ltc_futures_3m_4y.parquet"),
    "AVAX": ("avax02_golden.json", "avax_futures_3m_4y.parquet"),
    "WLD":  ("wld02_golden.json",  "wld_futures_3m_4y.parquet"),
    "OP":   ("op02_golden.json",   "op_futures_3m_4y.parquet"),
    "TIA":  ("tia02_golden.json",  "tia_futures_3m_4y.parquet"),
    "RENDER": ("render02_golden.json", "render_futures_3m_4y.parquet"),
    "BCH":  ("bch02_golden.json",  "bch_futures_3m_4y.parquet"),
    "XMR":  ("xmr02_golden.json",  "xmr_futures_3m_4y.parquet"),
    "SUI":  ("sui02_golden.json",  "sui_futures_3m_4y.parquet"),
    "FET":  ("fet02_golden.json",  "fet_futures_3m_4y.parquet"),
    "ORDI": ("ordi02_golden.json", "ordi_futures_3m_4y.parquet"),
    "NEAR": ("near02_golden.json", "near_futures_3m_4y.parquet"),
    "TAO":  ("tao02_golden.json",  "tao_futures_3m_4y.parquet"),
    "AAVE": ("aave02_golden.json", "aave_futures_3m_4y.parquet"),
    "ENA":  ("ena02_golden.json",  "ena_futures_3m_4y.parquet"),
    "HYPE": ("hype02_golden.json", "hype_futures_3m_4y.parquet"),
}


def load_config(coin: str) -> dict:
    cfg_file = ROOT / "config" / "strategies" / COIN_MAP[coin][0]
    if not cfg_file.exists():
        raise FileNotFoundError(f"Config not found: {cfg_file}")
    with open(cfg_file, "r", encoding="utf-8") as f:
        return json.load(f)


def load_data(coin: str) -> pl.DataFrame:
    data_file = ROOT / "data" / COIN_MAP[coin][1]
    if not data_file.exists():
        raise FileNotFoundError(f"Data not found: {data_file}")
    return pl.read_parquet(data_file)


def _coin_to_symbol(coin: str) -> str:
    return f"{str(coin).upper()}USDT"


def ensure_backtest_data_fresh(coins: list[str], *, years: int = 2, min_fresh_hours: float = 18.0) -> None:
    symbols = [_coin_to_symbol(c) for c in coins]
    print(f"[DATA] Checking freshness for {len(symbols)} symbols")
    asyncio.run(sync_backtest_data(symbols, interval="3m", years=years, force_full=False, min_fresh_hours=min_fresh_hours))


def run_backtest(coin: str, verbose: bool = True, use_decision_chain: bool = False) -> dict:
    t0 = time.time()
    cfg = load_config(coin)
    
    sig = cfg.get("signal", cfg)
    ex = cfg.get("exit_rules", cfg)

    edge_thr = float(sig.get("edge_threshold", 0.015))
    omega_range = sig.get("omega_range", [0.660, 4.0])
    omega_low = float(omega_range[0])
    omega_high = float(omega_range[1])
    vol_max = float(sig.get("volume_ratio_max", 0.40))

    _rp = float(ex.get("risk_pct", 0.05))
    risk_pct = _rp / 100.0 if _rp > 1.0 else _rp
    atr_sl = float(ex.get("atr_sl_multiplier", 2.0))
    atr_period = int(ex.get("atr_period", 14))
    trail = float(ex.get("trailing_step", 2.0))
    max_rr = float(ex.get("max_rr", 5.0))
    cooldown = int(ex.get("cooldown_bars", 20))
    confirm = int(ex.get("confirm_bars", 1))
    max_hold = int(ex.get("max_hold_bars", 25))
    cost_per_side = float(cfg.get("cost_model", {}).get("total_per_side", 0.0006))

    vpe_profile = cfg.get("vpe_profile", {})
    offline_env = cfg.get("offline_env", {})
    omega_low_mult = float(offline_env.get("VPE_POST_OMEGA_LOW_MULT", 1.0)) if offline_env.get("VPE_POST_OMEGA_MODE") == "mult" else 1.0
    omega_high_mult = float(offline_env.get("VPE_POST_OMEGA_HIGH_MULT", 1.0)) if offline_env.get("VPE_POST_OMEGA_MODE") == "mult" else 1.0

    post_omega_low = float(omega_low * omega_low_mult)

    post_omega_low = float(sig.get("post_omega_low", omega_low * omega_low_mult))
    post_omega_high = float(sig.get("post_omega_high", omega_high * omega_high_mult))
    post_vol_max = float(sig.get("post_vol_max", vol_max))

    use_kf = sig.get("kappa_direction_filter", False)
    use_af = sig.get("adx_filter", False)
    adx_threshold = float(sig.get("adx_threshold", 25.0))

    prev_env: dict[str, str | None] = {}

    def _push_env(updates: dict) -> None:
        for key, val in updates.items():
            if key not in prev_env:
                prev_env[key] = os.environ.get(key)
            os.environ[key] = str(val) if not isinstance(val, bool) else ("1" if val else "0")

    _push_env(vpe_profile)
    _push_env(offline_env)
    for key in sig:
        if key.startswith("VPE_") or key.startswith("POST_") or key.startswith("VOLUME_"):
            _push_env({key: sig[key]})

    try:
        df = load_data(coin)
        n_bars = len(df)
        years = n_bars / (365.25 * 24 * 20)
        ind = precompute(df)

        if use_decision_chain:
            sig_r, sig_s, dc_diag = generate_signals_decision_chain(ind, sig, ex, coin)
            vpe_diag = {}
        else:
            sig_r, sig_s = gen_edge_touch_signals(ind["h_max_4h"], ind["l_min_4h"], ind["c"], edge_thr)
            sig_r, sig_s, vpe_diag = vpe_filter_signals(ind["o"], ind["h"], ind["lo"], ind["c"], ind["v"], ind["regime_state"], sig_r, sig_s)
            sig_r, sig_s = filter_signals_post_vpe(
                sig_r, sig_s, ind["omega"], ind["is_event"], ind["vol_ratio"], ind["kappa_mom5"], ind["adx"], ind["pdi"], ind["mdi"],
                post_omega_low, post_omega_high, post_vol_max, use_kf, use_af, adx_threshold,
            )
            dc_diag = {}

        prs = bt_v4(ind["h"], ind["lo"], ind["c"], ind["o"], sig_r, sig_s, atr_sl, atr_period, trail, max_rr, cooldown, confirm, max_hold, cost_per_side)
        m = calc_metrics(prs, years, risk_pct)
        if m is None:
            m = {
                "n_trades": 0, "n_yr": 0.0, "total_R": 0.0, "avg_R": 0.0, "wr": 0.0, "pf": 0.0,
                "max_dd_R": 0.0, "max_cl": 0, "ann_pct": 0.0, "dd_pct": 0.0, "r_dd": 0.0,
            }
        elapsed = time.time() - t0
    except Exception as e:
        print(f"[ERROR] {coin}: {e}")
        return {"coin": coin, "error": str(e)}
    finally:
        for key, old_value in prev_env.items():
            if old_value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old_value

    if verbose:
        print(f"\n{'='*50} {coin} {'='*50}")
        print(f"  Bars: {n_bars:,} | Years: {years:.2f} | Signals: {len(sig_r):,} | Time: {elapsed:.1f}s")
        
        if use_decision_chain:
            print(f"  Chain: decision_chain_v1")
            diag_summary = format_decision_chain_diag(dc_diag)
            print(f"  DC Diag: {diag_summary}")
        else:
            print(f"  VPE Diag: in={vpe_diag.get('input_signals', 0)} kept={vpe_diag.get('kept_signals', 0)} wall={vpe_diag.get('wall_hit_keep', 0)} trend={vpe_diag.get('trend_push_block', 0)}")
        
        print(
            f"  Perf: WR={m.get('wr', 0):.1%} PF={m.get('pf', 0):.2f} "
            f"DD={m.get('dd_pct', 0):.1f}% Ann={m.get('ann_pct', 0):.1f}% R/DD={m.get('r_dd', 0):.1f} "
            f"Trades={len(prs)} CL={m.get('max_cl', 0)}"
        )

    result: dict = {"coin": coin, "trades": len(prs), **m}
    if use_decision_chain:
        result["dc_diag"] = dc_diag
    return result


def _env_float(key: str, default: float) -> float:
    raw = os.environ.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    return float(raw)


def generate_signals_decision_chain(ind: dict, sig: dict, ex: dict, coin: str = "") -> tuple:
    n = len(ind["c"])
    if n == 0:
        return np.array([]), np.array([]), {}

    # 加载优化的DC v1参数
    coin_key = coin.upper() if coin else ""
    dc_params = DC_V1_PARAMS.get(coin_key, {}).get("params", {})
    
    # quiet: parameter exploration can call this many times
    
    edge_thr = float(sig.get("edge_threshold", sig.get("edge_thr", 0.015)))
    omega_range = sig.get("omega_range", [0.660, 4.0])
    omega_low = float(omega_range[0])
    omega_high = float(omega_range[1])
    omega_low_mult = float(sig.get("omega_low_mult", 1.0))
    omega_high_mult = float(sig.get("omega_high_mult", 1.0))
    effective_omega_low = omega_low * omega_low_mult
    effective_omega_high = omega_high * omega_high_mult
    
    v_rev_min = _env_float("VPE_V_REV_MIN", float(dc_params.get("v_rev_min", sig.get("v_rev_min", 1.2))))
    k_rev_max = _env_float("VPE_K_REV_MAX", float(dc_params.get("k_rev_max", sig.get("k_rev_max", 0.8))))
    e_rev_max = _env_float("VPE_E_REV_MAX", float(dc_params.get("e_rev_max", sig.get("e_rev_max", 0.8))))
    k_trend_min = _env_float("VPE_K_TREND_MIN", float(dc_params.get("k_trend_min", sig.get("k_trend_min", 1.4))))
    e_trend_min = _env_float("VPE_E_TREND_MIN", float(dc_params.get("e_trend_min", sig.get("e_trend_min", 1.4))))
    v_vac_max = _env_float("VPE_V_VAC_MAX", float(sig.get("v_vac_max", 0.7)))
    k_vac_min = _env_float("VPE_K_VAC_MIN", float(sig.get("k_vac_min", 1.5)))
    e_vac_min = _env_float("VPE_E_VAC_MIN", float(sig.get("e_vac_min", 1.5)))
    

    cooldown_bars = int(ex.get("cooldown_bars", 20))
    
    sig_r, sig_s = [], []
    dc_diag = {"regime_range": 0, "regime_trend": 0, "regime_exhaustion": 0, "touch_high": 0, "touch_low": 0, "vpe_open_reverse": 0, "vpe_sleep_reverse": 0, "vpe_wait_confirm": 0, "vpe_recheck": 0}

    h_max_4h, l_min_4h, close = ind["h_max_4h"], ind["l_min_4h"], ind["c"]
    v_ratio, k_ratio = ind["vol_ratio"], ind["kappa_mom5"]
    omega = ind["omega"]

    for i in range(n):
        if np.isnan(h_max_4h[i]) or np.isnan(l_min_4h[i]) or h_max_4h[i] <= 0:
            continue

        v = v_ratio[i] if not np.isnan(v_ratio[i]) else 1.0
        k = k_ratio[i] if not np.isnan(k_ratio[i]) else 1.0
        e = k

        ctx = run_decision_chain(
            coin="", bar_idx=i, close=close[i], h_max_4h=h_max_4h[i], l_min_4h=l_min_4h[i], edge_thr=edge_thr,
            v_ratio=v, k_ratio=k, e_ratio=e,
            turn_ratio_20=0.8,
            turnover_surge_consec=0, last_exit_bar=-999, cooldown_bars=cooldown_bars,
            is_up_bar=close[i] >= close[i-1] if i > 0 else False,
            is_down_bar=close[i] <= close[i-1] if i > 0 else False,
            omega=omega[i] if not np.isnan(omega[i]) else 0.0,
            omega_low=effective_omega_low, omega_high=effective_omega_high,
            v_rev_min=v_rev_min, k_rev_max=k_rev_max, e_rev_max=e_rev_max,
            k_trend_min=k_trend_min, e_trend_min=e_trend_min,
            v_vac_max=v_vac_max, k_vac_min=k_vac_min, e_vac_min=e_vac_min,
        )
        

        if ctx.regime.value == "RANGE":
            dc_diag["regime_range"] += 1
        elif ctx.regime.value == "TREND":
            dc_diag["regime_trend"] += 1
        elif ctx.regime.value == "EXHAUSTION":
            dc_diag["regime_exhaustion"] += 1

        if ctx.edge_touch.value == "HIGH":
            dc_diag["touch_high"] += 1
        elif ctx.edge_touch.value == "LOW":
            dc_diag["touch_low"] += 1

        if ctx.final_action == "OPEN_REVERSE":
            dc_diag["vpe_open_reverse"] += 1
            sig_r.append(i)
            sig_s.append(1)
        elif ctx.final_action == "SLEEP_REVERSE":
            dc_diag["vpe_sleep_reverse"] += 1
        elif ctx.final_action == "WAIT_CONFIRM":
            dc_diag["vpe_wait_confirm"] += 1
        elif ctx.final_action == "RECHECK_REVERSE":
            dc_diag["vpe_recheck"] += 1

    dc_diag["kept_signals"] = len(sig_r)
    return np.array(sig_r), np.array(sig_s), dc_diag


def format_decision_chain_diag(diag: dict) -> str:
    return f"range={diag.get('regime_range', 0)} trend={diag.get('regime_trend', 0)} exhaust={diag.get('regime_exhaustion', 0)} high={diag.get('touch_high', 0)} low={diag.get('touch_low', 0)} open={diag.get('vpe_open_reverse', 0)} sleep={diag.get('vpe_sleep_reverse', 0)} wait={diag.get('vpe_wait_confirm', 0)} recheck={diag.get('vpe_recheck', 0)}"


def main():
    parser = argparse.ArgumentParser(description="V5 Backtest Runner")
    parser.add_argument("--coin", nargs="+", help="Coin(s) to backtest")
    parser.add_argument("--json", action="store_true", help="JSON output")
    parser.add_argument("--dc", action="store_true", help="Use Decision Chain V1")
    parser.add_argument("--fresh", action="store_true", help="Ensure data is fresh")
    args = parser.parse_args()

    coins = args.coin if args.coin else ["BTC", "ETH", "SOL"]
    if args.fresh:
        ensure_backtest_data_fresh(coins)

    results = []
    for coin in coins:
        r = run_backtest(coin, verbose=True, use_decision_chain=args.dc)
        results.append(r)

    if args.json:
        print("\n" + json.dumps(results, indent=2, default=str))


if __name__ == "__main__":
    main()
