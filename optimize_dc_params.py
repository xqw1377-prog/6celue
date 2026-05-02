#!/usr/bin/env python3
"""
DC v1 快速优化 - 简化搜索
"""

from __future__ import annotations
import argparse
import json
import time
from pathlib import Path
import numpy as np
import polars as pl

from engine.backtest import bt_v4, precompute, calc_metrics
from engine.decision_chain import run_decision_chain, VPEThresholds

ROOT = Path(__file__).resolve().parent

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
    with open(ROOT / "config" / "strategies" / COIN_MAP[coin][0], "r", encoding="utf-8") as f:
        return json.load(f)


def load_data(coin: str) -> pl.DataFrame:
    return pl.read_parquet(ROOT / "data" / COIN_MAP[coin][1])


def run_bt(coin: str, cfg: dict, ind: dict, thresholds: VPEThresholds) -> dict:
    ex = cfg.get("exit_rules", cfg)
    sig = cfg.get("signal", cfg)
    
    atr_sl = float(ex.get("atr_sl_multiplier", 30.0))
    atr_period = int(ex.get("atr_period", 60))
    trail = float(ex.get("trailing_step", 0.25))
    max_rr = float(ex.get("max_rr", 4.0))
    cooldown = int(ex.get("cooldown_bars", 5))
    confirm = int(ex.get("confirm_bars", 8))
    max_hold = int(ex.get("max_hold_bars", 2880))
    cost_per_side = float(cfg.get("cost_model", {}).get("total_per_side", 0.0006))
    
    edge_thr = float(sig.get("edge_threshold", 0.015))
    omega_range = sig.get("omega_range", [0.660, 4.0])
    omega_low, omega_high = float(omega_range[0]), float(omega_range[1])
    
    sig_r, sig_s = [], []
    h_max_4h, l_min_4h, close = ind["h_max_4h"], ind["l_min_4h"], ind["c"]
    v_ratio, k_ratio = ind["vol_ratio"], ind["kappa_mom5"]
    omega = ind["omega"]
    
    for i in range(len(ind["c"])):
        if np.isnan(h_max_4h[i]) or np.isnan(l_min_4h[i]) or h_max_4h[i] <= 0:
            continue
        v = v_ratio[i] if not np.isnan(v_ratio[i]) else 1.0
        k = k_ratio[i] if not np.isnan(k_ratio[i]) else 1.0
        ctx = run_decision_chain(
            coin="", bar_idx=i, close=close[i], h_max_4h=h_max_4h[i], l_min_4h=l_min_4h[i], edge_thr=edge_thr,
            v_ratio=v, k_ratio=k, e_ratio=k, turn_ratio_20=0.8,
            turnover_surge_consec=0, last_exit_bar=-999, cooldown_bars=20,
            is_up_bar=close[i] >= close[i-1] if i > 0 else False,
            is_down_bar=close[i] <= close[i-1] if i > 0 else False,
            omega=omega[i] if not np.isnan(omega[i]) else 0.0,
            omega_low=omega_low, omega_high=omega_high, thresholds=thresholds,
        )
        if ctx.final_action == "OPEN_REVERSE":
            sig_r.append(i)
            sig_s.append(1)
    
    if len(sig_r) == 0:
        return {"wr": 0, "pf": 0, "trades": 0}
    
    prs = bt_v4(ind["h"], ind["lo"], ind["c"], ind["o"], np.array(sig_r), np.array(sig_s), 
                atr_sl, atr_period, trail, max_rr, cooldown, confirm, max_hold, cost_per_side)
    
    if len(prs) == 0:
        return {"wr": 0, "pf": 0, "trades": 0}
    
    n_bars = len(ind["c"])
    years = n_bars / (365.25 * 24 * 20)
    m = calc_metrics(prs, years, float(ex.get("risk_pct", 0.06)) / 100.0)
    
    return {"wr": m.get("wr", 0), "pf": m.get("pf", 0), "trades": len(prs)}


def optimize_coin(coin: str, cfg: dict, ind: dict) -> dict:
    print(f"\n{'='*50}\n{coin}")
    
    best = {"wr": 0, "pf": 0, "score": 0}
    best_p = None
    
    for v_rev in [0.8, 1.0, 1.2]:
        for k_rev in [0.6, 0.8]:
            for k_trend in [1.3, 1.5]:
                for e_trend in [1.5, 1.7]:
                    t = VPEThresholds(v_rev_min=v_rev, k_rev_max=k_rev, e_rev_max=0.8, k_trend_min=k_trend, e_trend_min=e_trend)
                    r = run_bt(coin, cfg, ind, t)
                    if r["wr"] >= 0.70 and r["trades"] >= 30:
                        score = r["pf"] * 100 + r["wr"] * 50
                        if score > best["score"]:
                            best = {**r, "score": score}
                            best_p = {"v_rev_min": v_rev, "k_rev_max": k_rev, "e_rev_max": 0.8, "k_trend_min": k_trend, "e_trend_min": e_trend}
    
    print(f"  WR={best.get('wr',0):.1%} PF={best.get('pf',0):.2f} Trades={best.get('trades',0)}")
    print(f"  Params: {best_p}")
    return {"coin": coin, "result": best, "params": best_p}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--coin", help="Single coin")
    parser.add_argument("--all", action="store_true")
    args = parser.parse_args()
    
    coins = [args.coin] if args.coin else (list(COIN_MAP.keys()) if args.all else list(COIN_MAP.keys())[:3])
    
    results = {}
    for coin in coins:
        t0 = time.time()
        cfg = load_config(coin)
        df = load_data(coin)
        ind = precompute(df)
        r = optimize_coin(coin, cfg, ind)
        results[coin] = r
        print(f"  Time: {time.time()-t0:.1f}s")
    
    with open(ROOT / "optimized_dc_params.json", "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, default=str)
    
    print("\n" + "="*50)
    print("SUMMARY")
    for coin, r in results.items():
        print(f"{coin}: WR={r['result'].get('wr',0):.1%} PF={r['result'].get('pf',0):.2f}")


if __name__ == "__main__":
    main()