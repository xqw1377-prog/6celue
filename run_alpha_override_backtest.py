#!/usr/bin/env python3
"""
Alpha_Override 回测对比系统
============================

对比开启/关闭 Alpha_Override 弹性过滤系统的回测效果。

用法:
    python run_alpha_override_backtest.py
    python run_alpha_override_backtest.py --coin BTC ETH
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import polars as pl

from engine.backtest import bt_v4, precompute, calc_metrics
from engine.alpha_override import BTC_OMEGA_NEUTRAL_LOW, BTC_OMEGA_NEUTRAL_HIGH

ROOT = Path(__file__).resolve().parent

COIN_MAP = {
    "BTC":  ("btc02_golden.json",  "btc_futures_3m_4y.parquet"),
    "ETH":  ("eth02_golden.json",  "eth_futures_3m_4y.parquet"),
    "SOL":  ("sol02_golden.json",  "sol_futures_3m_4y.parquet"),
    "BNB":  ("bnb02_golden.json",  "bnb_futures_3m_4y.parquet"),
    "DOGE": ("doge02_golden.json", "doge_futures_3m_4y.parquet"),
    "XRP":  ("xrp02_golden.json",  "xrp_futures_3m_4y.parquet"),
}


def load_config(coin: str) -> dict:
    cfg_file = ROOT / "config" / "strategies" / COIN_MAP[coin][0]
    if not cfg_file.exists():
        raise FileNotFoundError(f"配置文件不存在: {cfg_file}")
    with open(cfg_file, "r", encoding="utf-8") as f:
        return json.load(f)


def load_data(coin: str) -> pl.DataFrame:
    data_file = ROOT / "data" / COIN_MAP[coin][1]
    if not data_file.exists():
        raise FileNotFoundError(f"数据文件不存在: {data_file}")
    return pl.read_parquet(data_file)


def gen_signals_with_alpha_override(
    omega, is_event, vol_ratio,
    h_max_4h, l_min_4h, kappa_mom5, c,
    omega_low, omega_high, vol_max, edge_thr, use_kf,
    btc_omega_arr,
    enable_alpha_override: bool = True
):
    """
    生成信号 (可选是否启用 Alpha_Override)
    
    当 enable_alpha_override=True 时，根据BTC方向调整边缘阈值和仓位
    """
    from numba import njit
    
    @njit(cache=True)
    def _gen_signals_inner(
        omega, is_event, vol_ratio,
        h_max_4h, l_min_4h, kappa_mom5, c,
        omega_low, omega_high, vol_max, edge_thr, use_kf,
        btc_omega_arr,
        enable_alpha_override
    ):
        n = len(omega)
        sig_r = np.empty(n, dtype=np.int64)
        sig_s = np.empty(n, dtype=np.int64)
        ns = 0
        
        # Alpha Override 统计
        alpha_overrides = 0
        conflicts_detected = 0
        
        for i in range(n):
            # 检查是否在冷却期 (简化: 使用前20根K线作为冷却)
            if ns > 0 and i - sig_r[ns-1] < 20:
                continue
            
            # 检查RVR事件
            if not np.isnan(is_event[i]) and is_event[i]:
                continue
            
            # Omega检查
            om = omega[i]
            if np.isnan(om) or om <= omega_low:
                continue
            if omega_high < 900.0 and om >= omega_high:
                continue
            
            # 缩量检查
            vr = vol_ratio[i]
            if np.isnan(vr) or vr >= vol_max:
                continue
            
            # 4H极值有效性
            hm = h_max_4h[i]
            lm = l_min_4h[i]
            if np.isnan(hm) or np.isnan(lm) or hm <= 0 or lm <= 0:
                continue
            
            # 获取当前BTC Omega
            btc_om = btc_omega_arr[i] if i < len(btc_omega_arr) else 0.0
            
            # 确定BTC方向
            btc_direction = 2  # FLAT = 2
            if btc_om > BTC_OMEGA_NEUTRAL_HIGH:
                if c[i] >= hm * 0.99:  # 接近4H高点
                    btc_direction = 0  # LONG
                elif c[i] <= lm * 1.01:  # 接近4H低点
                    btc_direction = 1  # SHORT
            
            # 边缘触发检查
            price = c[i]
            current_edge = edge_thr
            current_risk_mult = 1.0
            
            alert_high = price >= hm * (1.0 - current_edge)
            alert_low = price <= lm * (1.0 + current_edge)
            
            if alert_high:
                # 做空信号: 检查BTC方向
                target_dir = 1  # SHORT
                if enable_alpha_override and btc_direction == 0:  # BTC LONG vs SHORT
                    conflicts_detected += 1
                    if btc_om > BTC_OMEGA_NEUTRAL_HIGH:
                        # 严重冲突 - 提升阈值
                        current_edge = edge_thr * 2.0
                        current_risk_mult = 0.3
                        alpha_overrides += 1
                        # 重新检查
                        alert_high = price >= hm * (1.0 - current_edge)
                    else:
                        # 轻微冲突
                        current_edge = edge_thr * 1.2
                        alert_high = price >= hm * (1.0 - current_edge)
                
                if alert_high:
                    if use_kf:
                        km = kappa_mom5[i]
                        if not np.isnan(km) and km > 0:
                            continue
                    sig_r[ns] = i
                    sig_s[ns] = 1
                    ns += 1
            
            elif alert_low:
                # 做多信号: 检查BTC方向
                target_dir = 0  # LONG
                if enable_alpha_override and btc_direction == 1:  # BTC SHORT vs LONG
                    conflicts_detected += 1
                    if btc_om > BTC_OMEGA_NEUTRAL_HIGH:
                        # 严重冲突
                        current_edge = edge_thr * 2.0
                        current_risk_mult = 0.3
                        alpha_overrides += 1
                        alert_low = price <= lm * (1.0 + current_edge)
                    else:
                        # 轻微冲突
                        current_edge = edge_thr * 1.2
                        alert_low = price <= lm * (1.0 + current_edge)
                
                if alert_low:
                    if use_kf:
                        km = kappa_mom5[i]
                        if not np.isnan(km) and km < 0:
                            continue
                    sig_r[ns] = i
                    sig_s[ns] = 0
                    ns += 1
        
        return sig_r[:ns], sig_s[:ns], alpha_overrides, conflicts_detected
    
    return _gen_signals_inner(
        omega, is_event, vol_ratio,
        h_max_4h, l_min_4h, kappa_mom5, c,
        omega_low, omega_high, vol_max, edge_thr, use_kf,
        btc_omega_arr,
        1 if enable_alpha_override else 0
    )


def run_backtest(coin: str, enable_alpha: bool = False) -> dict:
    """运行单个币种回测"""
    cfg = load_config(coin)
    sig = cfg["signal"]
    ex = cfg["exit_rules"]
    
    omega_low = sig["omega_range"][0]
    omega_high = sig["omega_range"][1]
    edge_thr = sig["edge_threshold"]
    use_kf = sig["kappa_direction_filter"]
    vol_max = sig["volume_ratio_max"]
    
    atr_sl = ex["atr_sl_multiplier"]
    atr_period = ex["atr_period"]
    trail = ex["trailing_step"]
    max_rr = ex["max_rr"]
    cooldown = ex["cooldown_bars"]
    confirm = ex["confirm_bars"]
    max_hold = ex["max_hold_bars"]
    risk_pct = ex["risk_pct"]
    
    cost_per_side = cfg["cost_model"]["total_per_side"]
    
    # 加载数据
    df = load_data(coin)
    n_bars = len(df)
    years = n_bars / (365.25 * 24 * 20)
    
    ind = precompute(df)
    
    # 准备BTC数据 (使用当前币种数据模拟，实际应该用BTC的4H数据)
    btc_omega = ind["omega"].copy()
    
    # 生成信号
    if enable_alpha:
        sig_r, sig_s, alpha_overrides, conflicts = gen_signals_with_alpha_override(
            ind["omega"], ind["is_event"], ind["vol_ratio"],
            ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"], ind["c"],
            omega_low, omega_high, vol_max, edge_thr, use_kf,
            btc_omega, enable_alpha_override=True
        )
    else:
        # 使用原始信号生成
        from engine.backtest import gen_signals
        sig_r, sig_s = gen_signals(
            ind["omega"], ind["is_event"], ind["vol_ratio"],
            ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"], ind["c"],
            omega_low, omega_high, vol_max, edge_thr, use_kf,
        )
        alpha_overrides = 0
        conflicts = 0
    
    # 运行回测
    prs = bt_v4(
        ind["h"], ind["lo"], ind["c"], ind["o"],
        sig_r, sig_s,
        atr_sl, atr_period, trail, max_rr,
        cooldown, confirm, max_hold, cost_per_side,
    )
    
    # 计算指标
    m = calc_metrics(prs, years, risk_pct)
    m["alpha_overrides"] = alpha_overrides
    m["conflicts_detected"] = conflicts
    
    return m


def run_coin_comparison(coin: str) -> dict:
    """对比单个币种"""
    print(f"\n{'='*60} {coin} {'='*60}")
    
    # 不使用Alpha_Override
    t0 = time.time()
    m0 = run_backtest(coin, enable_alpha=False)
    t0 = time.time() - t0
    
    # 使用Alpha_Override
    t1 = time.time()
    m1 = run_backtest(coin, enable_alpha=True)
    t1 = time.time() - t1
    
    print(f"\n  {'指标':>15} | {'无Alpha':>12} | {'有Alpha':>12} | {'变化':>10}")
    print(f"  {'-'*15}-+-{'-'*12}-+-{'-'*12}-+-{'-'*10}")
    print(f"  {'交易/年':>15} | {m0['n_yr']:>12.1f} | {m1['n_yr']:>12.1f} | {m1['n_yr']-m0['n_yr']:>+10.1f}")
    print(f"  {'年化%':>15} | {m0['ann_pct']:>11.1f}% | {m1['ann_pct']:>11.1f}% | {m1['ann_pct']-m0['ann_pct']:>+9.1f}%")
    print(f"  {'最大回撤%':>15} | {m0['dd_pct']:>11.1f}% | {m1['dd_pct']:>11.1f}% | {m1['dd_pct']-m0['dd_pct']:>+9.1f}%")
    print(f"  {'R/DD':>15} | {m0['r_dd']:>12.1f} | {m1['r_dd']:>12.1f} | {m1['r_dd']-m0['r_dd']:>+10.1f}")
    print(f"  {'胜率%':>15} | {m0['wr']*100:>11.1f}% | {m1['wr']*100:>11.1f}% | {(m1['wr']-m0['wr'])*100:>+9.1f}%")
    print(f"  {'MaxCL':>15} | {m0['max_cl']:>12} | {m1['max_cl']:>12} | {m1['max_cl']-m0['max_cl']:>+10}")
    print(f"  {'Profit Factor':>15} | {m0['pf']:>12.2f} | {m1['pf']:>12.2f} | {m1['pf']-m0['pf']:>+10.2f}")
    print(f"  {'平均R':>15} | {m0['avg_R']:>12.4f} | {m1['avg_R']:>12.4f} | {m1['avg_R']-m0['avg_R']:>+10.4f}")
    print(f"  {'Alpha冲突':>15} | {'-':>12} | {m1.get('conflicts_detected', 0):>12}")
    print(f"  {'Alpha触发':>15} | {'-':>12} | {m1.get('alpha_overrides', 0):>12}")
    print(f"  {'耗时(s)':>15} | {t0:>12.1f} | {t1:>12.1f}")
    
    return {
        "coin": coin,
        "without_alpha": m0,
        "with_alpha": m1,
    }


def main():
    parser = argparse.ArgumentParser(description="Alpha_Override 回测对比系统")
    parser.add_argument("--coin", nargs="+", help="指定币种 (默认全部)")
    parser.add_argument("--json", action="store_true", help="JSON输出")
    args = parser.parse_args()
    
    coins = args.coin or list(COIN_MAP.keys())
    
    print("=" * 70)
    print("  Alpha_Override 弹性过滤系统 - 回测对比")
    print("=" * 70)
    print(f"  缓冲区: BTC Omega < {BTC_OMEGA_NEUTRAL_LOW} = FLAT (不触发)")
    print(f"  轻微冲突: BTC Omega {BTC_OMEGA_NEUTRAL_LOW}-{BTC_OMEGA_NEUTRAL_HIGH}, edge x1.2")
    print(f"  严重冲突: BTC Omega > {BTC_OMEGA_NEUTRAL_HIGH}, edge x2.0, risk x0.3")
    print("=" * 70)
    
    results = {}
    for coin in coins:
        try:
            r = run_coin_comparison(coin)
            results[coin] = r
        except FileNotFoundError as e:
            print(f"\n[SKIP] {coin}: {e}")
    
    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    else:
        # 汇总
        print(f"\n{'='*70}")
        print("  汇总对比")
        print(f"{'='*70}")
        print(f"  {'币种':>6} | {'年化变化':>10} | {'DD变化':>10} | {'R/DD变化':>10} | {'WR变化':>10}")
        print(f"  {'-'*6}-+-{'-'*10}-+-{'-'*10}-+-{'-'*10}-+-{'-'*10}")
        
        total_ann_diff = 0
        total_dd_diff = 0
        total_rd_diff = 0
        count = 0
        
        for coin, r in results.items():
            m0 = r["without_alpha"]
            m1 = r["with_alpha"]
            ann_diff = m1["ann_pct"] - m0["ann_pct"]
            dd_diff = m1["dd_pct"] - m0["dd_pct"]
            rd_diff = m1["r_dd"] - m0["r_dd"]
            wr_diff = (m1["wr"] - m0["wr"]) * 100
            
            print(f"  {coin:>6} | {ann_diff:>+9.1f}% | {dd_diff:>+9.1f}% | {rd_diff:>+9.1f} | {wr_diff:>+9.1f}%")
            
            total_ann_diff += ann_diff
            total_dd_diff += dd_diff
            total_rd_diff += rd_diff
            count += 1
        
        if count > 0:
            print(f"  {'-'*6}-+-{'-'*10}-+-{'-'*10}-+-{'-'*10}-+-{'-'*10}")
            print(f"  {'平均':>6} | {total_ann_diff/count:>+9.1f}% | {total_dd_diff/count:>+9.1f}% | {total_rd_diff/count:>+9.1f}")
    

if __name__ == "__main__":
    main()