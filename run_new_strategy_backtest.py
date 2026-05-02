#!/usr/bin/env python3
"""
[8502-Elite] 新策略快速回测
=========================
"""

import json
import sys
from pathlib import Path
from dataclasses import dataclass

import polars as pl
import numpy as np

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"

COIN_MAP = {
    "ZEC": ("zec02_golden.json", "zec_futures_3m_4y.parquet"),
    "ENJ": ("enj02_golden.json", "enj_futures_3m_4y.parquet"),
    "AVAX": ("avax02_golden.json", "avax_futures_3m_4y.parquet"),
}


def load_config(coin: str) -> dict:
    cfg_file = ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"
    if not cfg_file.exists():
        return None
    with open(cfg_file, "r", encoding="utf-8") as f:
        return json.load(f)


def load_data(coin: str) -> pl.DataFrame:
    data_file = DATA_DIR / f"{coin.lower()}_futures_3m_4y.parquet"
    return pl.read_parquet(data_file)


def fast_backtest(df: pl.DataFrame, config: dict) -> dict:
    """快速回测"""
    n = len(df)
    
    H = df["high"].to_numpy()
    L = df["low"].to_numpy()
    C = df["close"].to_numpy()
    V = df["volume"].to_numpy()
    
    amp = np.abs(C[1:] - C[:-1])
    amp = np.concatenate([[0], amp])
    
    kappa_window = 480
    kappa = np.zeros(n)
    omega = np.full(n, np.nan)
    
    for i in range(kappa_window, n):
        vol_sum = np.sum(V[i-kappa_window:i])
        amp_sum = np.sum(amp[i-kappa_window:i])
        if vol_sum > 0:
            kappa[i] = amp_sum / vol_sum
            theoretical = V[i] * kappa[i]
            if theoretical > 0:
                omega[i] = amp[i] / theoretical
    
    tr = np.zeros(n)
    for i in range(1, n):
        tr[i] = max(H[i] - L[i], abs(H[i] - C[i-1]), abs(L[i] - C[i-1]))
    
    atr = np.full(n, np.nan)
    cs = np.cumsum(tr)
    for i in range(13, n):
        atr[i] = (cs[i] - cs[i-14]) / 14
    
    omega_lo = 1.6
    omega_hi = 5.0
    vol_max = 0.4
    edge_thr = 0.005
    
    vol_mean = np.full(n, np.nan)
    for i in range(kappa_window, n):
        vol_mean[i] = np.mean(V[i-kappa_window:i])
    
    vol_ratio = np.full(n, np.nan)
    for i in range(kappa_window, n):
        if vol_mean[i] > 0:
            vol_ratio[i] = V[i] / vol_mean[i]
    
    h4h = np.full(n, np.nan)
    l4l = np.full(n, np.nan)
    for i in range(80, n):
        h4h[i] = np.max(H[i-80:i-1])
        l4l[i] = np.min(L[i-80:i-1])
    
    signals = []
    for i in range(100, n):
        om = omega[i]
        if om <= omega_lo or om >= omega_hi:
            continue
        vr = vol_ratio[i]
        if vr >= vol_max or np.isnan(vr):
            continue
        hh4 = h4h[i]
        ll4 = l4l[i]
        if np.isnan(hh4) or np.isnan(ll4):
            continue
        
        c = C[i]
        if c >= hh4 * (1.0 - edge_thr):
            signals.append((i, 1))
        elif c <= ll4 * (1.0 + edge_thr):
            signals.append((i, 0))
    
    atr_sl = 12.0
    trail_step = 0.6
    cooldown = 5
    cost_per_side = 0.0006
    
    trades = []
    last_exit = -999
    
    for sig_bar, sig_side in signals:
        if sig_bar <= last_exit + cooldown:
            continue
        if np.isnan(atr[sig_bar]) or atr[sig_bar] <= 0:
            continue
        
        entry_price = C[sig_bar]
        sd = atr[sig_bar] * atr_sl
        
        if sig_side == 0:
            stop_loss = entry_price - sd
        else:
            stop_loss = entry_price + sd
        
        best_r = 0.0
        
        for i in range(sig_bar + 1, n):
            c = C[i]
            l = L[i]
            h = H[i]
            
            current_r = (c - entry_price) / sd if sig_side == 0 else (entry_price - c) / sd
            
            if current_r > best_r:
                best_r = current_r
            
            roi = best_r
            
            if roi >= 2.0:
                drawdown_pct = 0.30
            elif roi >= 1.0:
                drawdown_pct = 0.25
            elif roi >= 0.5:
                drawdown_pct = 0.20
            else:
                drawdown_pct = 0.20
            
            hwm_r = best_r
            trigger_r = hwm_r * (1 - drawdown_pct)
            
            if current_r <= trigger_r and hwm_r >= trail_step:
                pnl_r = current_r - (entry_price * cost_per_side / sd)
                outcome = "tp" if pnl_r > 0 else "sl"
                trades.append((pnl_r, outcome))
                last_exit = i
                break
            
            if sig_side == 0 and l <= stop_loss:
                pnl_r = -trail_step - (entry_price * cost_per_side / sd)
                trades.append((pnl_r, "sl"))
                last_exit = i
                break
            elif sig_side == 1 and h >= stop_loss:
                pnl_r = -trail_step - (entry_price * cost_per_side / sd)
                trades.append((pnl_r, "sl"))
                last_exit = i
                break
    
    if not trades:
        return {"total_trades": 0, "win_rate": 0.0, "total_pnl_r": 0.0, "ann_return": 0.0}
    
    pnls = [t[0] for t in trades]
    wins = sum(1 for p in pnls if p > 0)
    n_trades = len(trades)
    total_pnl = sum(pnls)
    
    years = n / (480 * 365)
    ann_return = total_pnl / years if years > 0 else 0.0
    
    return {
        "total_trades": n_trades,
        "winning_trades": wins,
        "win_rate": wins / n_trades * 100,
        "total_pnl_r": total_pnl,
        "avg_r": total_pnl / n_trades,
        "ann_return": ann_return,
    }


def run_coin(coin: str) -> dict:
    try:
        config = load_config(coin)
    except:
        config = None
    
    df = load_data(coin)
    n = len(df)
    years = n / (480 * 365)
    
    metrics = fast_backtest(df, config)
    
    print(f"\n{'='*50}")
    print(f"  {coin} | {years:.1f}年 | {n:,}K线")
    print(f"{'='*50}")
    print(f"  交易:    {metrics['total_trades']}")
    print(f"  胜率:    {metrics['win_rate']:.1f}%")
    print(f"  总盈亏:   {metrics['total_pnl_r']:+.4f}R")
    print(f"  年化:    {metrics['ann_return']:+.2f}R/年")
    
    return metrics


def main():
    coins = sys.argv[1:] if len(sys.argv) > 1 else ["ZEC", "ENJ", "AVAX"]
    
    print(f"\n{'#'*50}")
    print(f"  [8502-Elite] 新策略回测")
    print(f"{'#'*50}")
    
    results = []
    for coin in coins:
        m = run_coin(coin)
        results.append((coin, m))
    
    if results:
        total_pnl = sum(r[1]["total_pnl_r"] for r in results)
        total_trades = sum(r[1]["total_trades"] for r in results)
        avg_win = sum(r[1]["win_rate"] for r in results) / len(results)
        
        print(f"\n{'='*50}")
        print(f"  汇总: {len(results)}币种 | 总交易:{total_trades} | 胜率:{avg_win:.1f}% | 总盈亏:{total_pnl:+.4f}R")


if __name__ == "__main__":
    main()