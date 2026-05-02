#!/usr/bin/env python3
"""
Pure-Trend 回测对比系统
=======================

对比标准V5 vs Pure-Trend (废除超时平仓和硬性盈亏比止盈)

用法:
    python run_pure_trend_backtest.py
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import polars as pl
from numba import njit

from engine.backtest import precompute, calc_metrics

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
    with open(cfg_file, "r", encoding="utf-8") as f:
        return json.load(f)


def load_data(coin: str) -> pl.DataFrame:
    data_file = ROOT / "data" / COIN_MAP[coin][1]
    return pl.read_parquet(data_file)


# Standard V4 backtest with cost
@njit(cache=True)
def bt_v4_standard(
    H, L, C, O,
    sig_r, sig_s,
    atr_sl, atr_period, trail_step, max_rr,
    cooldown, confirm, max_hold_bars, cost_per_side,
):
    """标准V4回测: 含CLOSE_TIMEOUT和CLOSE_MAX_RR"""
    n = len(H)
    tr = np.empty(n)
    tr[0] = H[0] - L[0]
    for i in range(1, n):
        tr[i] = max(H[i] - L[i], abs(H[i] - C[i - 1]), abs(L[i] - C[i - 1]))
    atr = np.full(n, np.nan)
    cs = np.cumsum(tr)
    for i in range(atr_period - 1, n):
        atr[i] = (cs[i] - (cs[i - atr_period] if i >= atr_period else 0.0)) / atr_period

    ns = len(sig_r)
    out = np.empty(ns)
    ntrades = 0
    last_exit = -1

    for si in range(ns):
        sb = sig_r[si]
        side = sig_s[si]
        eb = sb + confirm
        if eb >= n or eb <= last_exit + cooldown:
            continue
        if np.isnan(atr[sb]):
            continue

        ep_raw = O[eb]
        sd = atr[sb] * atr_sl
        if sd < 1e-12 or ep_raw < 1e-12:
            continue

        if side == 0:
            ep = ep_raw * (1.0 + cost_per_side)
        else:
            ep = ep_raw * (1.0 - cost_per_side)

        best_r = 0.0
        if side == 0:
            tsl = ep - sd
        else:
            tsl = ep + sd

        exited = False
        for tb in range(eb, min(eb + max_hold_bars, n)):
            if tb > last_exit + cooldown:
                if side == 0:
                    pnl_r = (C[tb] - ep) / sd
                else:
                    pnl_r = (ep - C[tb]) / sd

                if pnl_r <= -1.0:
                    out[ntrades] = -1.0
                    ntrades += 1
                    last_exit = tb
                    exited = True
                    break

                if pnl_r > best_r:
                    best_r = pnl_r
                    if side == 0:
                        new_tsl = ep + (best_r - trail_step) * sd
                        if new_tsl > tsl:
                            tsl = new_tsl
                    else:
                        new_tsl = ep - (best_r - trail_step) * sd
                        if new_tsl < tsl:
                            tsl = new_tsl

                # CLOSE_MAX_RR - 硬性盈亏比止盈 (标准版)
                if best_r >= max_rr:
                    pr = max_rr - trail_step
                    exit_cost = ep * cost_per_side / sd
                    pr -= exit_cost
                    out[ntrades] = pr
                    ntrades += 1
                    last_exit = tb
                    exited = True
                    break

                # CLOSE_TIMEOUT - 超时平仓 (标准版)
                if tb >= eb + max_hold_bars - 1:
                    pr = pnl_r - (ep * cost_per_side / sd)
                    out[ntrades] = pr
                    ntrades += 1
                    last_exit = tb
                    exited = True
                    break

        if not exited:
            if side == 0:
                pnl_r = (C[n-1] - ep) / sd
            else:
                pnl_r = (ep - C[n-1]) / sd
            pr = pnl_r - (ep * cost_per_side / sd)
            out[ntrades] = pr
            ntrades += 1
            last_exit = n - 1

    return out[:ntrades]


# Pure-Trend 回测: 无CLOSE_TIMEOUT, 无CLOSE_MAX_RR
@njit(cache=True)
def bt_v4_pure_trend(
    H, L, C, O,
    sig_r, sig_s,
    atr_sl, atr_period, trail_step, max_rr,  # max_rr参数保留但不使用
    cooldown, confirm, max_hold_bars, cost_per_side,
):
    """Pure-Trend回测: 废除CLOSE_TIMEOUT和CLOSE_MAX_RR"""
    n = len(H)
    tr = np.empty(n)
    tr[0] = H[0] - L[0]
    for i in range(1, n):
        tr[i] = max(H[i] - L[i], abs(H[i] - C[i - 1]), abs(L[i] - C[i - 1]))
    atr = np.full(n, np.nan)
    cs = np.cumsum(tr)
    for i in range(atr_period - 1, n):
        atr[i] = (cs[i] - (cs[i - atr_period] if i >= atr_period else 0.0)) / atr_period

    ns = len(sig_r)
    out = np.empty(ns)
    ntrades = 0
    last_exit = -1

    for si in range(ns):
        sb = sig_r[si]
        side = sig_s[si]
        eb = sb + confirm
        if eb >= n or eb <= last_exit + cooldown:
            continue
        if np.isnan(atr[sb]):
            continue

        ep_raw = O[eb]
        sd = atr[sb] * atr_sl
        if sd < 1e-12 or ep_raw < 1e-12:
            continue

        if side == 0:
            ep = ep_raw * (1.0 + cost_per_side)
        else:
            ep = ep_raw * (1.0 - cost_per_side)

        best_r = 0.0
        if side == 0:
            tsl = ep - sd
        else:
            tsl = ep + sd

        exited = False
        # Pure-Trend: 不限制max_hold_bars，让利润奔跑
        for tb in range(eb, n):
            if tb > last_exit + cooldown:
                if side == 0:
                    pnl_r = (C[tb] - ep) / sd
                else:
                    pnl_r = (ep - C[tb]) / sd

                if pnl_r <= -1.0:
                    out[ntrades] = -1.0
                    ntrades += 1
                    last_exit = tb
                    exited = True
                    break

                if pnl_r > best_r:
                    best_r = pnl_r
                    if side == 0:
                        new_tsl = ep + (best_r - trail_step) * sd
                        if new_tsl > tsl:
                            tsl = new_tsl
                    else:
                        new_tsl = ep - (best_r - trail_step) * sd
                        if new_tsl < tsl:
                            tsl = new_tsl

                # Pure-Trend: 禁用CLOSE_MAX_RR - 不设盈亏比天花板
                # Pure-Trend: 禁用CLOSE_TIMEOUT - 不设超时

        if not exited:
            if side == 0:
                pnl_r = (C[n-1] - ep) / sd
            else:
                pnl_r = (ep - C[n-1]) / sd
            pr = pnl_r - (ep * cost_per_side / sd)
            out[ntrades] = pr
            ntrades += 1
            last_exit = n - 1

    return out[:ntrades]


# 信号生成 (与标准V5一致)
@njit(cache=True)
def gen_signals(
    omega, is_event, vol_ratio,
    h_max_4h, l_min_4h, kappa_mom5, c,
    omega_low, omega_high, vol_max, edge_thr, use_kf,
):
    n = len(omega)
    sig_r = np.empty(n, dtype=np.int64)
    sig_s = np.empty(n, dtype=np.int64)
    ns = 0

    for i in range(n):
        if ns > 0 and i - sig_r[ns-1] < 20:
            continue
        if not np.isnan(is_event[i]) and is_event[i]:
            continue
        om = omega[i]
        if np.isnan(om) or om <= omega_low:
            continue
        if omega_high < 900.0 and om >= omega_high:
            continue
        vr = vol_ratio[i]
        if np.isnan(vr) or vr >= vol_max:
            continue
        hm = h_max_4h[i]
        lm = l_min_4h[i]
        if np.isnan(hm) or np.isnan(lm) or hm <= 0 or lm <= 0:
            continue
        price = c[i]
        alert_high = price >= hm * (1.0 - edge_thr)
        alert_low = price <= lm * (1.0 + edge_thr)
        if alert_high:
            if use_kf:
                km = kappa_mom5[i]
                if not np.isnan(km) and km > 0:
                    continue
            sig_r[ns] = i
            sig_s[ns] = 1
            ns += 1
        elif alert_low:
            if use_kf:
                km = kappa_mom5[i]
                if not np.isnan(km) and km < 0:
                    continue
            sig_r[ns] = i
            sig_s[ns] = 0
            ns += 1

    return sig_r[:ns], sig_s[:ns]


def run_coin(coin: str) -> dict:
    """运行单个币种对比"""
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

    df = load_data(coin)
    n_bars = len(df)
    years = n_bars / (365.25 * 24 * 20)

    ind = precompute(df)

    sig_r, sig_s = gen_signals(
        ind["omega"], ind["is_event"], ind["vol_ratio"],
        ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"], ind["c"],
        omega_low, omega_high, vol_max, edge_thr, use_kf,
    )

    # 标准V5回测
    t0 = time.time()
    prs0 = bt_v4_standard(
        ind["h"], ind["lo"], ind["c"], ind["o"],
        sig_r, sig_s,
        atr_sl, atr_period, trail, max_rr,
        cooldown, confirm, max_hold, cost_per_side,
    )
    m0 = calc_metrics(prs0, years, risk_pct)
    t0 = time.time() - t0

    # Pure-Trend回测
    t1 = time.time()
    prs1 = bt_v4_pure_trend(
        ind["h"], ind["lo"], ind["c"], ind["o"],
        sig_r, sig_s,
        atr_sl, atr_period, trail, max_rr,
        cooldown, confirm, max_hold, cost_per_side,
    )
    m1 = calc_metrics(prs1, years, risk_pct)
    t1 = time.time() - t1

    return {
        "coin": coin,
        "standard": m0,
        "pure_trend": m1,
        "time_standard": t0,
        "time_pure_trend": t1,
    }


def main():
    parser = argparse.ArgumentParser(description="Pure-Trend 回测对比")
    parser.add_argument("--coin", nargs="+", help="指定币种")
    args = parser.parse_args()

    coins = args.coin or list(COIN_MAP.keys())

    print("=" * 70)
    print("  Pure-Trend 回测对比 - 废除CLOSE_TIMEOUT和CLOSE_MAX_RR")
    print("=" * 70)

    results = {}
    for coin in coins:
        print(f"\n[运行] {coin}...", end=" ", flush=True)
        r = run_coin(coin)
        results[coin] = r
        print("完成")

        m0 = r["standard"]
        m1 = r["pure_trend"]
        print(f"  标准V5: 年化{m0['ann_pct']:.1f}% DD{m0['dd_pct']:.1f}% R/DD{m0['r_dd']:.1f}")
        print(f"  Pure:   年化{m1['ann_pct']:.1f}% DD{m1['dd_pct']:.1f}% R/DD{m1['r_dd']:.1f}")
        print(f"  变化:   年化{m1['ann_pct']-m0['ann_pct']:+.1f}% DD{m1['dd_pct']-m0['dd_pct']:+.1f}% R/DD{m1['r_dd']-m0['r_dd']:+.1f}")

    # 汇总
    print(f"\n{'='*70}")
    print("  汇总对比")
    print(f"{'='*70}")
    print(f"  {'币种':>6} | {'年化变化':>10} | {'DD变化':>10} | {'R/DD变化':>10} | {'WR变化':>10}")
    print(f"  {'-'*6}-+-{'-'*10}-+-{'-'*10}-+-{'-'*10}-+-{'-'*10}")

    total_ann = 0
    total_dd = 0
    total_rd = 0
    for coin, r in results.items():
        m0 = r["standard"]
        m1 = r["pure_trend"]
        ann_d = m1["ann_pct"] - m0["ann_pct"]
        dd_d = m1["dd_pct"] - m0["dd_pct"]
        rd_d = m1["r_dd"] - m0["r_dd"]
        wr_d = (m1["wr"] - m0["wr"]) * 100
        print(f"  {coin:>6} | {ann_d:>+9.1f}% | {dd_d:>+9.1f}% | {rd_d:>+9.1f} | {wr_d:>+9.1f}%")
        total_ann += ann_d
        total_dd += dd_d
        total_rd += rd_d

    n = len(results)
    print(f"  {'-'*6}-+-{'-'*10}-+-{'-'*10}-+-{'-'*10}-+-{'-'*10}")
    print(f"  {'平均':>6} | {total_ann/n:>+9.1f}% | {total_dd/n:>+9.1f}% | {total_rd/n:>+9.1f}")


if __name__ == "__main__":
    main()
