#!/usr/bin/env python3
"""
V5 六币种回测运行器
==================

V5 多维精调优化: 出场4D + 信号5D + confirm_bars/max_hold 微调。
目标: 年化+20%, 胜率+3%, 同时保持风控约束。

读取 config/strategies/*.json 配置, 加载 data/*.parquet 数据,
运行回测引擎, 输出各币种指标。

用法:
    python run_v5.py                    # 运行全部 6 币种
    python run_v5.py --coin BTC         # 只跑 BTC
    python run_v5.py --coin BTC ETH     # 跑 BTC + ETH
    python run_v5.py --json             # JSON 格式输出
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import polars as pl

from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics

ROOT = Path(__file__).resolve().parent

# 币种 -> config 文件 + 数据文件
COIN_MAP = {
    "BTC":  ("btc02_golden.json",  "btc_futures_3m_4y.parquet"),
    "ETH":  ("eth02_golden.json",  "eth_futures_3m_4y.parquet"),
    "SOL":  ("sol02_golden.json",  "sol_futures_3m_4y.parquet"),
    "BNB":  ("bnb02_golden.json",  "bnb_futures_3m_4y.parquet"),
    "DOGE": ("doge02_golden.json", "doge_futures_3m_4y.parquet"),
    "XRP":  ("xrp02_golden.json",  "xrp_futures_3m_4y.parquet"),
    "ADA":  ("ada02_golden.json",  "ada_futures_3m_4y.parquet"),
    "DOT":  ("dot02_golden.json",  "dot_futures_3m_4y.parquet"),
    "LINK": ("link02_golden.json", "link_futures_3m_4y.parquet"),
    "LTC":  ("ltc02_golden.json",  "ltc_futures_3m_4y.parquet"),
    "TAO":  ("tao02_golden.json",  "tao_futures_3m_4y.parquet"),
    "AAVE": ("aave02_golden.json", "aave_futures_3m_4y.parquet"),
}


def load_config(coin: str) -> dict:
    cfg_file = ROOT / "config" / "strategies" / COIN_MAP[coin][0]
    if not cfg_file.exists():
        raise FileNotFoundError(f"配置文件不存在: {cfg_file}")
    with open(cfg_file, "r") as f:
        return json.load(f)


def load_data(coin: str) -> pl.DataFrame:
    data_file = ROOT / "data" / COIN_MAP[coin][1]
    if not data_file.exists():
        raise FileNotFoundError(f"数据文件不存在: {data_file}")
    return pl.read_parquet(data_file)


def run_coin(coin: str, verbose: bool = True) -> dict | None:
    """运行单个币种的 V5 回测, 返回指标 dict"""
    t0 = time.time()

    cfg = load_config(coin)
    sig = cfg["signal"]
    ex = cfg["exit_rules"]

    # 信号层参数
    omega_low = sig["omega_range"][0]
    omega_high = sig["omega_range"][1]
    edge_thr = sig["edge_threshold"]
    use_kf = sig["kappa_direction_filter"]
    vol_max = sig["volume_ratio_max"]

    # 出场层参数
    atr_sl = ex["atr_sl_multiplier"]
    atr_period = ex["atr_period"]
    trail = ex["trailing_step"]
    max_rr = ex["max_rr"]
    cooldown = ex["cooldown_bars"]
    confirm = ex["confirm_bars"]
    max_hold = ex["max_hold_bars"]
    risk_pct = ex["risk_pct"]

    # 成本
    cost_per_side = cfg["cost_model"]["total_per_side"]

    # 加载数据 + 预计算指标
    df = load_data(coin)
    n_bars = len(df)
    years = n_bars / (365.25 * 24 * 20)  # 3M bars -> years

    ind = precompute(df)

    # 生成信号
    sig_r, sig_s = gen_signals(
        ind["omega"], ind["is_event"], ind["vol_ratio"],
        ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"],
        ind["c"],
        omega_low, omega_high, vol_max, edge_thr, use_kf,
    )

    # 运行回测
    prs = bt_v4(
        ind["h"], ind["lo"], ind["c"], ind["o"],
        sig_r, sig_s,
        atr_sl, atr_period, trail, max_rr,
        cooldown, confirm, max_hold, cost_per_side,
    )

    # 计算指标
    m = calc_metrics(prs, years, risk_pct)
    elapsed = time.time() - t0

    if verbose and m:
        print(f"\n{'='*50} {coin} {'='*50}")
        print(f"  K线: {n_bars:,} | 年数: {years:.2f} | 信号: {len(sig_r):,} | 耗时: {elapsed:.1f}s")
        print(f"  配置: ATR止损={atr_sl} 追踪步长={trail} Omega=[{omega_low},{omega_high}) 边缘阈值={edge_thr} 确认={confirm} 最大持仓={max_hold}")
        print(f"  ─────────────────────────────────────────────────")
        print(f"  每年交易: {m['n_yr']:>7.1f} | 总笔数: {m['n_trades']}")
        print(f"  年化%:    {m['ann_pct']:>7.1f}% | 最大回撤: {m['dd_pct']:.1f}% | 收益回撤比: {m['r_dd']:.1f}")
        print(f"  胜率:     {m['wr']*100:>7.1f}% | 最大连亏: {m['max_cl']} | 盈亏比: {m['pf']:.2f}")
        print(f"  平均R:    {m['avg_R']:>7.4f} | 总计R: {m['total_R']:.2f}")

    return m


def jit_warmup():
    """Numba JIT 编译预热"""
    d = np.array([100.0, 101.0, 99.0, 100.5, 102.0])
    db = np.zeros(5, dtype=np.bool_)
    di = np.array([0], dtype=np.int64)
    _ = bt_v4(d, d, d, d, di, di, 1.0, 2, 0.5, 8.0, 5, 0, 480, 0.0006)
    _ = gen_signals(d, db, d, d, d, d, d, 1.0, 5.0, 0.5, 0.001, True)


def main():
    parser = argparse.ArgumentParser(description="V5 六币种回测运行器")
    parser.add_argument(
        "--coin", nargs="+", choices=list(COIN_MAP.keys()),
        help="指定币种 (默认全部)",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON 格式结果")
    args = parser.parse_args()

    coins = args.coin or list(COIN_MAP.keys())

    print("=" * 110)
    print("  V5 十二币种回测引擎 — 多维精调优化 (出场4维 + 信号5维 + 确认/最大持仓)")
    print(f"  成本: 手续费=0.04%/边 + 滑点=0.02%/边 = 0.12% 双边")
    print(f"  风险: 5% (固定金额, 非复利)")
    print("=" * 110)

    print("\n[JIT 编译预热...]", end=" ", flush=True)
    jit_warmup()
    print("完成\n")

    results = {}
    for coin in coins:
        try:
            m = run_coin(coin, verbose=not args.json)
            if m:
                results[coin] = m
        except FileNotFoundError as e:
            print(f"\n[SKIP] {coin}: {e}", file=sys.stderr)

    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    else:
        # 汇总表
        print(f"\n{'='*110}")
        print(f"  V5 汇总 (风险=5%, 含成本 0.12% 双边)")
        print(f"{'='*110}")
        print(f"  {'币种':>6} | {'每年交易':>7} | {'年化%':>8} | {'回撤%':>6} | {'收益回撤比':>5} | {'胜率%':>6} | {'最大连亏':>5} | {'盈亏比':>5} | {'平均R':>7}")
        print(f"  {'-'*6}-+-{'-'*7}-+-{'-'*8}-+-{'-'*6}-+-{'-'*5}-+-{'-'*6}-+-{'-'*5}-+-{'-'*5}-+-{'-'*7}")
        for coin in coins:
            if coin not in results:
                continue
            m = results[coin]
            print(
                f"  {coin:>6} | {m['n_yr']:>7.1f} | {m['ann_pct']:>7.1f}% | {m['dd_pct']:>5.1f}% | {m['r_dd']:>5.1f} | "
                f"{m['wr']*100:>5.1f}% | {m['max_cl']:>5} | {m['pf']:>5.2f} | {m['avg_R']:>7.4f}"
            )


if __name__ == "__main__":
    main()
