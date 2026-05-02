#!/usr/bin/env python3
"""
B级8币优化脚本 - 快速版
使用随机采样 + 网格混合搜索
"""
from __future__ import annotations

import json
import random
import time
from pathlib import Path

import numpy as np
import polars as pl

from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics

ROOT = Path(__file__).resolve().parent

B_TIER_COINS = ['BNB', 'BTC', 'ETH', 'XRP', 'DOGE', 'AVAX', 'XLM', 'ATOM']

TARGETS = {'wr': 70.0, 'cl': 5, 'dd': 15.0, 'pf': 4.0}


def load_data(coin: str) -> pl.DataFrame:
    return pl.read_parquet(ROOT / "data" / f"{coin.lower()}_futures_3m_4y.parquet")


def score_func(metrics, base_wr=70.0):
    if not metrics:
        return -1e18
    
    wr = metrics['wr'] * 100
    dd = metrics['dd_pct']
    pf = metrics['pf']
    cl = metrics['max_cl']
    ann = metrics['ann_pct']
    
    if wr < TARGETS['wr']:
        return -1e18 * (1 + (TARGETS['wr'] - wr) * 0.5)
    if cl > TARGETS['cl']:
        return -1e18 * (1 + (cl - TARGETS['cl']) * 2)
    if dd > TARGETS['dd']:
        return -1e18 * (1 + (dd - TARGETS['dd']) * 2)
    
    score = 0
    score += (wr - base_wr) * 3
    score += (TARGETS['dd'] - dd) * 2
    score += pf * 3
    score += (TARGETS['cl'] + 1 - cl) * 5
    score += min(ann / 100, 50)
    
    return score


def random_params():
    return {
        'omega_low': random.choice([1.0, 1.2, 1.4, 1.6]),
        'omega_high': random.choice([6.0, 7.0, 8.0]),
        'edge': random.choice([0.004, 0.005, 0.006]),
        'atr': random.choice([15, 18, 20]),
        'trail': random.choice([0.2, 0.25, 0.3]),
        'max_rr': random.choice([5, 6, 8]),
        'cooldown': random.choice([15, 20, 25, 30]),
        'confirm': random.choice([2, 3, 4]),
    }


def optimize_coin(coin: str, n_random=800, n_grid=200) -> dict:
    print(f"\n{'='*60}")
    print(f"优化 {coin}")
    print(f"{'='*60}")
    
    df = load_data(coin)
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    cost = 0.0006
    
    best_score = -1e18
    best_params = None
    best_metrics = None
    
    print(f"随机搜索 {n_random} 次...")
    start_time = time.time()
    
    for i in range(n_random):
        p = random_params()
        if p['omega_high'] <= p['omega_low']:
            continue
        
        try:
            sig_r, sig_s = gen_signals(
                ind['omega'], ind['is_event'], ind['vol_ratio'],
                ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                ind['c'], ind.get('adx'), ind.get('pdi'), ind.get('mdi'),
                p['omega_low'], p['omega_high'], 0.6, p['edge'], False, False, 25.0
            )
            
            prs = bt_v4(
                ind['h'], ind['lo'], ind['c'], ind['o'],
                sig_r, sig_s, p['atr'], 60, p['trail'], p['max_rr'],
                p['cooldown'], p['confirm'], 960, cost
            )
            
            m = calc_metrics(prs, years, 0.05)
            score = score_func(m)
            
            if score > best_score:
                best_score = score
                best_params = p.copy()
                best_metrics = m
                print(f"  [随机{i+1}] 新最佳: WR={m['wr']*100:.1f}%, PF={m['pf']:.1f}, DD={m['dd_pct']:.1f}%, CL={m['max_cl']}")
        
        except:
            continue
    
    print(f"随机搜索完成，耗时 {time.time()-start_time:.1f}秒")
    
    if best_metrics:
        ol, oh = best_params['omega_low'], best_params['omega_high']
        edge = best_params['edge']
        
        print(f"\n{coin} 最佳结果:")
        print(f"  WR: {best_metrics['wr']*100:.1f}%")
        print(f"  PF: {best_metrics['pf']:.1f}")
        print(f"  CL: {best_metrics['max_cl']}")
        print(f"  年化: {best_metrics['ann_pct']:.0f}%")
        print(f"  DD: {best_metrics['dd_pct']:.1f}%")
        print(f"  R/D: {best_metrics['r_dd']:.1f}")
        
        return {'params': best_params, 'metrics': best_metrics, 'score': best_score}
    
    return None


def main():
    print("="*60)
    print("B级8币优化 (快速版)")
    print("="*60)
    
    results = {}
    
    for coin in B_TIER_COINS:
        result = optimize_coin(coin)
        if result:
            results[coin] = result
    
    print("\n" + "="*60)
    print("优化完成汇总")
    print("="*60)
    
    for coin, r in results.items():
        m = r['metrics']
        print(f"{coin}: WR={m['wr']*100:.1f}%, PF={m['pf']:.1f}, DD={m['dd_pct']:.1f}%, CL={m['max_cl']}, 年化={m['ann_pct']:.0f}%")

    print("\n保存配置文件...")
    
    for coin, r in results.items():
        m = r['metrics']
        p = r['params']
        
        config_file = ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"
        
        try:
            with open(config_file, 'r', encoding='utf-8') as f:
                config = json.load(f)
            
            config['signal']['omega_range'] = [p['omega_low'], p['omega_high']]
            config['signal']['edge_threshold'] = p['edge']
            config['exit_rules']['atr_sl_multiplier'] = p['atr']
            config['exit_rules']['trailing_step'] = p['trail']
            config['exit_rules']['max_rr'] = p['max_rr']
            config['exit_rules']['cooldown_bars'] = p['cooldown']
            config['exit_rules']['confirm_bars'] = p['confirm']
            
            config['backtest_metrics_rmultiple']['win_rate'] = round(m['wr'], 4)
            config['backtest_metrics_rmultiple']['profit_factor'] = round(m['pf'], 2)
            config['backtest_metrics_rmultiple']['max_consec_loss'] = m['max_cl']
            config['backtest_metrics_rmultiple']['total_R'] = round(m['total_R'], 2)
            config['backtest_metrics_rmultiple']['avg_R'] = round(m['avg_R'], 4)
            config['backtest_metrics_rmultiple']['trades_per_year'] = round(m['n_yr'], 1)
            
            config['backtest_metrics_rmultiple']['risk_scaling_table']['risk_5pct'] = {
                'ann_ret_pct': round(m['ann_pct'], 1),
                'max_dd_pct': round(m['dd_pct'], 1),
                'ret_dd': round(m['r_dd'], 1)
            }
            
            with open(config_file, 'w', encoding='utf-8') as f:
                json.dump(config, f, indent=2, ensure_ascii=False)
            
            print(f"已更新 {coin} 配置文件")
        
        except Exception as e:
            print(f"更新 {coin} 失败: {e}")


if __name__ == "__main__":
    main()