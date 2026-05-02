#!/usr/bin/env python3
"""
V5 交易端运行脚本
==================

完美复刻 V5 回测策略, 输出可执行交易指令。
V5 新增: confirm_bars 确认入场 + max_hold_bars 最大持仓 + 各币种独立优化参数。

模式:
  1. 历史验证 (--verify): 用 batch 引擎精确验证策略指标与 config JSON 完全一致
  2. 实时模式 (--live):   接收 JSON 格式 K 线, 实时输出交易信号

用法:
    # 历史验证 — 全部 6 币种
    python trade_v5.py --verify

    # 历史验证 — 指定币种
    python trade_v5.py --verify --coin BTC ETH

    # 实时模式 — 从 stdin 读取 JSON K 线
    python trade_v5.py --live --coin BTC

    # 实时模式 — 监听文件 (前端写入, 交易端读取)
    python trade_v5.py --live --coin BTC --input klines.jsonl

前端集成:
    前端每 3 分钟推送一根 K 线 (JSON):
    {"coin": "BTC", "timestamp": "2026-04-06T12:00:00Z", "open": 84000,
     "high": 84100, "low": 83900, "close": 84050, "volume": 123.45}

    交易端返回事件 (JSON):
    {"event": "OPEN_LONG", "coin": "BTC", "entry_price": 84050.05,
     "stop_loss": 80250.00, "risk_distance": 3800.05, ...}
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import polars as pl

from engine.backtest import precompute, gen_signals, bt_v4, calc_metrics
from engine.trader import V4LiveTrader, Bar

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
    """加载策略配置"""
    cfg_path = ROOT / "config" / "strategies" / COIN_MAP[coin][0]
    with open(cfg_path) as f:
        return json.load(f)


def create_trader(coin: str) -> V4LiveTrader:
    """从 config JSON 创建 Trader 实例"""
    cfg_path = ROOT / "config" / "strategies" / COIN_MAP[coin][0]
    return V4LiveTrader.from_config(str(cfg_path), coin=coin)


# ═══════════════════════════════════════════════════
# 模式 1: 历史验证 (batch 引擎, 与回测完全一致)
# ═══════════════════════════════════════════════════

def verify_coin(coin: str) -> dict:
    """用 batch 引擎验证 — 与 run_v5.py 完全相同的代码路径"""
    cfg = load_config(coin)
    data_path = ROOT / "data" / COIN_MAP[coin][1]
    df = pl.read_parquet(data_path)
    t0 = time.time()

    sig = cfg["signal"]
    ex = cfg["exit_rules"]
    cost = cfg["cost_model"]

    # 预计算指标 (与 run_v5.py 完全相同)
    data = precompute(df)
    n = data["n"]
    years = n / (365.25 * 24 * 20)

    # 生成信号 (与 run_v5.py 完全相同)
    sig_r, sig_s = gen_signals(
        data["omega"], data["is_event"], data["vol_ratio"],
        data["h_max_4h"], data["l_min_4h"], data["kappa_mom5"], data["c"],
        sig["omega_range"][0], sig["omega_range"][1],
        sig["volume_ratio_max"], sig["edge_threshold"],
        sig["kappa_direction_filter"],
    )

    # 回测 (与 run_v5.py 完全相同)
    prs = bt_v4(
        data["h"], data["lo"], data["c"], data["o"],
        sig_r, sig_s,
        ex["atr_sl_multiplier"], ex["atr_period"],
        ex["trailing_step"], ex["max_rr"],
        ex["cooldown_bars"], ex["confirm_bars"], ex["max_hold_bars"],
        cost["total_per_side"],
    )

    elapsed = time.time() - t0
    metrics = calc_metrics(prs, years, ex["risk_pct"])

    return {
        "coin": coin,
        "n_bars": n,
        "years": round(years, 2),
        "elapsed": round(elapsed, 1),
        "metrics": metrics,
    }


def run_verify(coins: list[str]):
    """历史验证模式 — 使用 batch 引擎精确验证"""
    print("=" * 110)
    print("  V5 交易引擎 — 历史验证 (batch 引擎, 与回测完全一致)")
    print("=" * 110)

    results = []
    for coin in coins:
        print(f"\n{'='*50} {coin} {'='*50}")
        result = verify_coin(coin)
        results.append(result)
        m = result["metrics"]
        if m:
            print(f"  K线: {result['n_bars']:,} | 年数: {result['years']} | 耗时: {result['elapsed']}s")
            print(f"  交易/年: {m['n_yr']:>7.1f} | 总笔数: {m['n_trades']}")
            print(f"  年化%:   {m['ann_pct']:>7.1f}% | DD%: {m['dd_pct']:.1f}% | R/DD: {m['r_dd']:.1f}")
            print(f"  WR%:     {m['wr']*100:>7.1f}% | MaxCL: {m['max_cl']} | PF: {m['pf']:.2f}")
            print(f"  avg_R:   {m['avg_R']:>7.4f} | total_R: {m['total_R']:.2f}")

    # 与 config 基准对比
    print(f"\n{'='*110}")
    print("  对比验证: batch 引擎 vs config JSON 基准")
    print(f"{'='*110}")
    print(f"  {'币种':>6} | {'指标':>8} | {'引擎输出':>10} | {'config基准':>10} | {'状态':>4}")
    print(f"  {'-'*6}-+-{'-'*8}-+-{'-'*10}-+-{'-'*10}-+-{'-'*4}")

    all_pass = True
    for result in results:
        coin = result["coin"]
        m = result["metrics"]
        if not m:
            print(f"  {coin:>6} | {'—':>8} | {'无交易':>10} | {'—':>10} | SKIP")
            continue

        cfg = load_config(coin)
        bm = cfg["backtest_metrics_rmultiple"]
        rs = bm["risk_scaling_table"]["risk_5pct"]

        checks = [
            ("ann_pct", m["ann_pct"], rs["ann_ret_pct"]),
            ("dd_pct", m["dd_pct"], rs["max_dd_pct"]),
            ("wr%", round(m["wr"] * 100, 1), round(bm["win_rate"] * 100, 1)),
            ("max_cl", m["max_cl"], bm["max_consec_loss"]),
            ("avg_R", m["avg_R"], bm["avg_R"]),
            ("total_R", m["total_R"], bm["total_R"]),
            ("pf", m["pf"], bm["profit_factor"]),
            ("n/yr", m["n_yr"], bm["trades_per_year"]),
        ]

        for name, actual, expected in checks:
            match = actual == expected
            if not match:
                all_pass = False
            status = "OK" if match else "DIFF"
            print(f"  {coin:>6} | {name:>8} | {str(actual):>10} | {str(expected):>10} | {status}")

    status_msg = "ALL MATCH — V5 策略完美复刻" if all_pass else "SOME DIFFERENCES (see above)"
    print(f"\n  {status_msg}")
    return all_pass


# ═══════════════════════════════════════════════════
# 模式 2: 实时交易
# ═══════════════════════════════════════════════════

def run_live(coins: list[str], input_file: str | None = None):
    """实时交易模式 — 从 stdin 或文件读取 JSON K 线"""
    traders = {coin: create_trader(coin) for coin in coins}

    print(json.dumps({
        "status": "ready",
        "coins": coins,
        "message": "V5 交易引擎就绪, 等待 K 线输入...",
        "format": "每行一个 JSON: {coin, timestamp, open, high, low, close, volume}",
    }, ensure_ascii=False), flush=True)

    source = open(input_file, "r") if input_file else sys.stdin

    try:
        for line in source:
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                print(json.dumps({"error": f"JSON 解析失败: {line[:100]}"}), flush=True)
                continue

            coin = data.get("coin", coins[0] if len(coins) == 1 else "")
            if coin not in traders:
                print(json.dumps({"error": f"未知币种: {coin}"}), flush=True)
                continue

            bar = Bar(
                timestamp=str(data.get("timestamp", "")),
                open=float(data["open"]),
                high=float(data["high"]),
                low=float(data["low"]),
                close=float(data["close"]),
                volume=float(data["volume"]),
            )

            events = traders[coin].on_bar(bar)
            for evt in events:
                print(json.dumps(evt.to_dict(), ensure_ascii=False), flush=True)

            # 无事件时也输出心跳 (可选)
            if not events:
                state = traders[coin].get_state()
                print(json.dumps({"heartbeat": True, **state}), flush=True)

    except KeyboardInterrupt:
        print(json.dumps({"status": "stopped"}), flush=True)
    finally:
        if input_file:
            source.close()


# ═══════════════════════════════════════════════════
# 主入口
# ═══════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(description="V5 交易端运行脚本")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--verify", action="store_true", help="历史验证模式")
    mode.add_argument("--live", action="store_true", help="实时交易模式")
    parser.add_argument("--coin", nargs="+", choices=list(COIN_MAP.keys()),
                        help="指定币种 (默认全部)")
    parser.add_argument("--input", type=str, help="实时模式: 输入文件路径 (默认 stdin)")
    args = parser.parse_args()

    coins = args.coin or list(COIN_MAP.keys())

    if args.verify:
        run_verify(coins)
    else:
        run_live(coins, input_file=args.input)


if __name__ == "__main__":
    main()
