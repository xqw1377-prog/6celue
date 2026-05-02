#!/usr/bin/env python3
"""24币种全面回测对比"""
import json
import os
from pathlib import Path

import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics

ROOT = Path(__file__).resolve().parent

COINS = [
    "AAVE", "ADA", "AVAX", "BCH", "BNB", "BTC", "DOGE", "ENA",
    "ETH", "FET", "HYPE", "LINK", "LTC", "NEAR", "OP", "ORDI",
    "RENDER", "SOL", "SUI", "TAO", "TIA", "WLD", "XMR", "XRP"
]

def load_cfg(coin):
    path = ROOT / f"config/strategies/{coin.lower()}02_golden.json"
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)

def load_data(coin):
    return pl.read_parquet(ROOT / f"data/{coin.lower()}_futures_3m_4y.parquet")

def run_backtest(coin):
    cfg = load_cfg(coin)
    df = load_data(coin)
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    cost = cfg.get("cost_model", {}).get("total_per_side", 0.0006)
    
    sig = cfg["signal"]
    ex = cfg["exit_rules"]
    
    sr, ss = gen_signals(
        ind["omega"], ind["is_event"], ind["vol_ratio"], ind["h_max_4h"], ind["l_min_4h"],
        ind["kappa_mom5"], ind["c"], ind.get("adx"), ind.get("pdi"), ind.get("mdi"),
        sig["omega_range"][0], sig["omega_range"][1], sig["volume_ratio_max"], sig["edge_threshold"],
        sig.get("kappa_direction_filter", False), sig.get("adx_filter", False), 25.0
    )
    prs = bt_v4(
        ind["h"], ind["lo"], ind["c"], ind["o"], sr, ss,
        ex["atr_sl_multiplier"], 60, ex["trailing_step"], ex["max_rr"],
        ex["cooldown_bars"], ex["confirm_bars"], ex["max_hold_bars"], cost
    )
    return calc_metrics(prs, years, ex.get("risk_pct", 0.05))

def get_baseline(cfg):
    rm = cfg.get("backtest_metrics_rmultiple", {})
    rs = rm.get("risk_scaling_table", {}).get("risk_5pct", {})
    return {
        "ann": rs.get("ann_ret_pct", rm.get("ann_ret_pct", 0)),
        "dd": rs.get("max_dd_pct", rm.get("max_dd_pct", 0)),
        "pf": rm.get("profit_factor", 0),
        "wr": rm.get("win_rate", 0),
        "cl": rm.get("max_consec_loss", 0),
    }

if __name__ == "__main__":
    results = []
    print("Loading configs...")
    for coin in COINS:
        try:
            cfg = load_cfg(coin)
            m = run_backtest(coin)
            base = get_baseline(cfg)
            results.append({
                "coin": coin,
                "ann": m["ann_pct"],
                "dd": m["dd_pct"],
                "pf": m["pf"],
                "wr": m["wr"] * 100,
                "cl": m["max_cl"],
                "ann_base": base["ann"],
                "dd_base": base["dd"],
                "pf_base": base["pf"],
                "ann_chg": m["ann_pct"] - base["ann"],
                "dd_chg": m["dd_pct"] - base["dd"],
                "pf_chg": m["pf"] - base["pf"],
                "r_dd": m["ann_pct"] / max(m["dd_pct"], 0.1),
            })
            print(f"  {coin}: OK")
        except Exception as e:
            print(f"  {coin}: FAILED - {e}")
    
    # Sort by Ann%
    results.sort(key=lambda x: x["ann"], reverse=True)
    
    print("\n" + "=" * 100)
    print(f"{'Coin':<8} {'Ann%':>8} {'Ann_chg':>8} {'DD%':>6} {'DD_chg':>7} {'PF':>6} {'PF_chg':>7} {'WR%':>6} {'CL':>4} {'R/DD':>8}")
    print("=" * 100)
    for r in results:
        ann_chg_str = f"{r['ann_chg']:+.0f}" if r['ann_chg'] != 0 else "-"
        dd_chg_str = f"{r['dd_chg']:+.1f}" if r['dd_chg'] != 0 else "-"
        pf_chg_str = f"{r['pf_chg']:+.2f}" if r['pf_chg'] != 0 else "-"
        print(f"{r['coin']:<8} {r['ann']:>8.0f} {ann_chg_str:>8} {r['dd']:>6.1f} {dd_chg_str:>7} {r['pf']:>6.2f} {pf_chg_str:>7} {r['wr']:>6.1f} {r['cl']:>4} {r['r_dd']:>8.1f}")
    
    print("=" * 100)
    print(f"\nTotal: {len(results)} coins")
    total_ann = sum(r['ann'] for r in results)
    avg_dd = sum(r['dd'] for r in results) / len(results)
    avg_pf = sum(r['pf'] for r in results) / len(results)
    print(f"Average Ann%: {total_ann/len(results):.1f}")
    print(f"Average DD%: {avg_dd:.1f}")
    print(f"Average PF: {avg_pf:.2f}")