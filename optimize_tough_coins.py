#!/usr/bin/env python3
"""专门优化 TAO/NEAR/BNB/BTC - 更宽松约束"""
import json
import random
from pathlib import Path

import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics

ROOT = Path(__file__).resolve().parent

SIG_SPACE = {
    "omega_low": [0.5, 0.7, 0.8, 0.9, 1.0, 1.2, 1.4, 1.6, 1.8, 2.0, 2.5, 3.0],
    "omega_high": [3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 12.0, 999.0],
    "vol_max": [0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 1.0],
    "edge": [0.002, 0.003, 0.004, 0.005, 0.006, 0.007, 0.008, 0.009, 0.01],
}
EX_SPACE = {
    "atr_sl": [10, 12, 14, 16, 18, 20, 22, 25, 28, 30, 35, 40],
    "trail": [0.1, 0.12, 0.15, 0.18, 0.2, 0.22, 0.25, 0.28, 0.3, 0.35],
    "max_rr": [2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 6.0, 7.0, 8.0],
    "cooldown": [3, 5, 8, 10, 15, 20, 25, 30, 40, 50],
    "confirm": [1, 2, 3, 4, 5, 6, 7, 8],
    "max_hold": [480, 720, 960, 1200, 1440, 1800, 2160, 2400, 2880],
    "risk_pct": [0.04, 0.05, 0.06],
}

def load_cfg(coin):
    with open(ROOT / f"config/strategies/{coin.lower()}02_golden.json", encoding="utf-8") as f:
        return json.load(f)

def score(m, base):
    ann_w = 3.0 if m["ann_pct"] > base["ann_pct"] else 1.0
    s = (m["ann_pct"] - base["ann_pct"]) * ann_w
    s += (m["pf"] - base["pf"]) * 3.0
    s += (base["dd_pct"] - m["dd_pct"]) * 50.0
    s += (base["max_cl"] - m["max_cl"]) * 10.0
    s += (m["wr"] - base["wr"]) * 200.0
    return s

def optimize(coin, iters=2000):
    random.seed(42)
    cfg = load_cfg(coin)
    df = pl.read_parquet(ROOT / f"data/{coin.lower()}_futures_3m_4y.parquet")
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    cost = cfg["cost_model"]["total_per_side"]
    
    sig0 = cfg["signal"]
    ex0 = cfg["exit_rules"]
    base = {
        "omega_low": sig0["omega_range"][0],
        "omega_high": sig0["omega_range"][1],
        "vol_max": sig0["volume_ratio_max"],
        "edge": sig0["edge_threshold"],
        "kappa": sig0.get("kappa_direction_filter", False),
        "adx": sig0.get("adx_filter", False),
        "atr_sl": ex0["atr_sl_multiplier"],
        "trail": ex0["trailing_step"],
        "max_rr": ex0["max_rr"],
        "cooldown": ex0["cooldown_bars"],
        "confirm": ex0["confirm_bars"],
        "max_hold": ex0["max_hold_bars"],
        "risk_pct": ex0.get("risk_pct", 0.05),
    }
    
    sr0, ss0 = gen_signals(ind["omega"], ind["is_event"], ind["vol_ratio"], ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"], ind["c"], ind.get("adx"), ind.get("pdi"), ind.get("mdi"), base["omega_low"], base["omega_high"], base["vol_max"], base["edge"], base["kappa"], base["adx"], 25.0)
    prs0 = bt_v4(ind["h"], ind["lo"], ind["c"], ind["o"], sr0, ss0, base["atr_sl"], 60, base["trail"], base["max_rr"], base["cooldown"], base["confirm"], base["max_hold"], cost)
    m0 = calc_metrics(prs0, years, base["risk_pct"])
    print(f"[{coin}] Baseline: Ann={m0['ann_pct']:.1f}%, DD={m0['dd_pct']:.1f}%, PF={m0['pf']:.2f}, WR={m0['wr']*100:.1f}%")
    
    best_m, best_p = None, None
    best_score = -1e18
    
    for _ in range(iters):
        p = {
            "omega_low": random.choice(SIG_SPACE["omega_low"]),
            "omega_high": random.choice(SIG_SPACE["omega_high"]),
            "vol_max": random.choice(SIG_SPACE["vol_max"]),
            "edge": random.choice(SIG_SPACE["edge"]),
            "kappa": random.choice([False, True]),
            "adx": random.choice([(False, 25.0), (True, 25.0)]),
            "atr_sl": random.choice(EX_SPACE["atr_sl"]),
            "trail": random.choice(EX_SPACE["trail"]),
            "max_rr": random.choice(EX_SPACE["max_rr"]),
            "cooldown": random.choice(EX_SPACE["cooldown"]),
            "confirm": random.choice(EX_SPACE["confirm"]),
            "max_hold": random.choice(EX_SPACE["max_hold"]),
            "risk_pct": random.choice(EX_SPACE["risk_pct"]),
        }
        if p["omega_high"] <= p["omega_low"]:
            continue
            
        use_adx, adx_thr = p["adx"]
        sr, ss = gen_signals(ind["omega"], ind["is_event"], ind["vol_ratio"], ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"], ind["c"], ind.get("adx"), ind.get("pdi"), ind.get("mdi"), p["omega_low"], p["omega_high"], p["vol_max"], p["edge"], p["kappa"], use_adx, adx_thr)
        if len(sr) < 50:
            continue
        prs = bt_v4(ind["h"], ind["lo"], ind["c"], ind["o"], sr, ss, p["atr_sl"], 60, p["trail"], p["max_rr"], p["cooldown"], p["confirm"], p["max_hold"], cost)
        if len(prs) < 50:
            continue
        m = calc_metrics(prs, years, p["risk_pct"])
        if not m:
            continue
        
        # 基本约束
        if m["dd_pct"] > m0["dd_pct"] + 2:
            continue
        if m["wr"] < m0["wr"] - 0.05:
            continue
            
        s = score(m, m0)
        if s > best_score:
            best_score = s
            best_m = m
            best_p = p
    
    if best_m:
        print(f"  -> Best: Ann={best_m['ann_pct']:.1f}%, DD={best_m['dd_pct']:.1f}%, PF={best_m['pf']:.2f}, WR={best_m['wr']*100:.1f}%")
        return best_m, best_p
    print("  -> No better config found")
    return None, None

if __name__ == "__main__":
    import sys
    coins = sys.argv[1:] if len(sys.argv) > 1 else ["TAO", "NEAR", "BNB", "BTC"]
    for coin in coins:
        m, p = optimize(coin, 2000)
        if m:
            print(f"  Params: {p}")
        print()