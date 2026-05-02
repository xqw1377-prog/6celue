#!/usr/bin/env python3
"""回测 8 个币种"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import polars as pl

from engine.backtest import precompute, gen_signals, bt_v4, calc_metrics

ROOT = Path(__file__).resolve().parent

COIN_MAP = {
    "AVAX":  ("avax02_golden.json",  "avax_futures_3m_4y.parquet"),
    "WLD":   ("wld02_golden.json",   "wld_futures_3m_4y.parquet"),
    "BNB":   ("bnb02_golden.json",   "bnb_futures_3m_4y.parquet"),
    "OP":    ("op02_golden.json",    "op_futures_3m_4y.parquet"),
    "TIA":   ("tia02_golden.json",   "tia_futures_3m_4y.parquet"),
    "RENDER":("render02_golden.json","render_futures_3m_4y.parquet"),
    "BTC":   ("btc02_golden.json",  "btc_futures_3m_4y.parquet"),
    "BCH":   ("bch02_golden.json",   "bch_futures_3m_4y.parquet"),
}

def load_config(coin: str) -> dict:
    cfg_file = ROOT / "config" / "strategies" / COIN_MAP[coin][0]
    with open(cfg_file, "r", encoding="utf-8") as f:
        return json.load(f)

def load_data(coin: str) -> pl.DataFrame:
    data_file = ROOT / "data" / COIN_MAP[coin][1]
    return pl.read_parquet(data_file)

def run_backtest(coin: str) -> dict | None:
    try:
        cfg = load_config(coin)
        df = load_data(coin)
    except Exception as e:
        print(f"  {coin}: 数据加载失败 - {e}")
        return None

    sig = cfg["signal"]
    ex = cfg["exit_rules"]
    cost = cfg.get("cost_model", {"total_per_side": 0.0006})

    omega_low = float(sig["omega_range"][0])
    omega_high = float(sig["omega_range"][1])
    vol_max = sig["volume_ratio_max"]
    edge_thr = sig["edge_threshold"]
    kappa_dir = sig["kappa_direction_filter"]
    use_adx = sig.get("adx_filter", False)
    adx_thr = sig.get("adx_threshold", 25.0)

    atr_sl = ex["atr_sl_multiplier"]
    atr_period = ex["atr_period"]
    trail_step = ex["trailing_step"]
    max_rr = ex["max_rr"]
    cooldown = ex["cooldown_bars"]
    confirm = ex["confirm_bars"]
    max_hold = ex["max_hold_bars"]
    risk_pct = ex["risk_pct"]

    pre = precompute(df)

    sig_r, sig_s = gen_signals(
        pre["omega"], pre["is_event"], pre["vol_ratio"],
        pre["h_max_4h"], pre["l_min_4h"],
        pre["kappa_mom5"], pre["c"], pre["adx"], pre["pdi"], pre["mdi"],
        omega_low, omega_high, vol_max, edge_thr, kappa_dir, use_adx, adx_thr
    )

    prs = bt_v4(
        pre["h"], pre["lo"], pre["c"], pre["o"], sig_r, sig_s,
        atr_sl, atr_period, trail_step, max_rr,
        cooldown, confirm, max_hold, cost["total_per_side"]
    )
    years = len(df) / (365.25 * 24 * 20)
    metrics = calc_metrics(prs, years, risk_pct)
    return metrics

if __name__ == "__main__":
    print("=" * 80)
    print(f"{'Coin':<8} {'Ann%':<8} {'DD%':<8} {'#Trades':<10} {'DD':<8} {'PF':<8} {'BestR':<8}")
    print("=" * 80)

    for coin in ["XMR", "SUI", "FET", "ORDI", "SOL", "ETH", "XRP", "LTC"]:
        m = run_backtest(coin)
        if m:
            ann = m.get("ann_return_pct", 0)
            dd = m.get("max_drawdown_pct", 0)
            trades = m.get("num_trades", 0)
            pf = m.get("profit_factor", 0)
            best = m.get("best_return", 0)
            print(f"{coin:<8} {ann:<8.2f} {dd:<8.2f} {trades:<10} {m.get('max_dd_value', 0):<8.1f} {pf:<8.2f} {best:<8.2f}")
        else:
            print(f"{coin:<8} FAILED")

    print("=" * 80)