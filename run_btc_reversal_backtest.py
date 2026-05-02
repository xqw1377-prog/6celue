#!/usr/bin/env python3
"""
BTC 反转平仓回测
===============
对比有无 Smart_Reverse_Exit 的效果。

Smart_Reverse_Exit 逻辑 (trader.py 第1106-1179行):
- BTC方向反转时根据ROI分类处理:
  - ROI > 100%: 70%平仓，30%改为0.2R追踪
  - 50% < ROI <= 100%: 50%平仓，SL移至保本
  - 0% < ROI <= 50%: 收紧SL到保本，不平仓
  - ROI <= 0: 全部平仓

用法:
    python run_btc_reversal_backtest.py
    python run_btc_reversal_backtest.py --reversal  # 只跑反转版本
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parent

COIN_MAP = {
    "BTC": ("btc02_golden.json", "btc_futures_3m_4y.parquet"),
    "DOGE": ("doge02_golden.json", "doge_futures_3m_4y.parquet"),
    "AAVE": ("aave02_golden.json", "aave_futures_3m_4y.parquet"),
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


def precompute(df: pl.DataFrame) -> dict:
    from engine.physics import SingularityPhysics

    phys = SingularityPhysics(window_size=480).enrich(df)

    c = phys["close"].to_numpy().astype(np.float64)
    h = phys["high"].to_numpy().astype(np.float64)
    lo = phys["low"].to_numpy().astype(np.float64)
    v = phys["volume"].to_numpy().astype(np.float64)
    o_arr = phys["open"].to_numpy().astype(np.float64)

    omega_raw = phys["omega"].to_list()
    omega = np.array(
        [float(x) if x is not None else np.nan for x in omega_raw], dtype=np.float64
    )

    entity = np.abs(c - o_arr)
    n = len(c)

    # 4H 极值
    h_max_4h = np.full(n, np.nan)
    l_min_4h = np.full(n, np.nan)
    for i in range(81, n):
        h_max_4h[i] = np.max(h[i - 80 : i])
        l_min_4h[i] = np.min(lo[i - 80 : i])

    # 24H 均量
    vol_cs = np.cumsum(v)
    vol_mean = np.full(n, np.nan)
    for i in range(479, n):
        vol_mean[i] = (vol_cs[i] - (vol_cs[i - 480] if i >= 480 else 0.0)) / 480

    # RVR 事件
    ent_cs = np.cumsum(entity)
    ent_mean = np.full(n, np.nan)
    for i in range(479, n):
        ent_mean[i] = (ent_cs[i] - (ent_cs[i - 480] if i >= 480 else 0.0)) / 480

    is_event = np.zeros(n, dtype=np.bool_)
    for i in range(n):
        if not np.isnan(ent_mean[i]) and ent_mean[i] > 0:
            is_event[i] = entity[i] > ent_mean[i] * 3.0

    # 缩量比
    vol_ratio = np.full(n, np.nan)
    for i in range(n):
        if not np.isnan(vol_mean[i]) and vol_mean[i] > 0:
            vol_ratio[i] = v[i] / vol_mean[i]

    # kappa
    kappa_raw = phys["kappa"].to_list()
    kappa = np.array(
        [float(x) if x is not None else np.nan for x in kappa_raw], dtype=np.float64
    )
    kappa_roll5 = np.full(n, np.nan)
    kcs = np.cumsum(np.nan_to_num(kappa, nan=0.0))
    kcount = np.cumsum(~np.isnan(kappa)).astype(np.int64)
    for i in range(4, n):
        start = i - 4
        cnt = kcount[i] - (kcount[start - 1] if start > 0 else 0)
        if cnt >= 5:
            kappa_roll5[i] = (kcs[i] - (kcs[start - 1] if start > 0 else 0.0)) / 5
    kappa_mom5 = kappa - kappa_roll5

    return {
        "c": c,
        "h": h,
        "lo": lo,
        "o": o_arr,
        "v": v,
        "omega": omega,
        "is_event": is_event,
        "vol_ratio": vol_ratio,
        "h_max_4h": h_max_4h,
        "l_min_4h": l_min_4h,
        "kappa_mom5": kappa_mom5,
        "n": n,
    }


def gen_signals(
    precomp: dict,
    omega_low: float,
    omega_high: float,
    vol_max: float,
    edge_thr: float,
    use_kappa_filter: bool,
):
    """信号生成 (与 backtest.py 一致)"""
    omega = precomp["omega"]
    is_event = precomp["is_event"]
    vol_ratio = precomp["vol_ratio"]
    h_max_4h = precomp["h_max_4h"]
    l_min_4h = precomp["l_min_4h"]
    kappa_mom5 = precomp["kappa_mom5"]
    close = precomp["c"]

    n = len(omega)
    rows = []
    sides = []

    for i in range(n):
        if is_event[i]:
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

        c_val = close[i]
        ah = c_val >= hm * (1.0 - edge_thr)
        al = c_val <= lm * (1.0 + edge_thr)

        if ah:
            if use_kappa_filter:
                km = kappa_mom5[i]
                if not np.isnan(km) and km > 0:
                    continue
            rows.append(i)
            sides.append(1)  # short
        elif al:
            if use_kappa_filter:
                km = kappa_mom5[i]
                if not np.isnan(km) and km < 0:
                    continue
            rows.append(i)
            sides.append(0)  # long

    return np.array(rows, dtype=np.int64), np.array(sides, dtype=np.int64)


def bt_v4_base(
    H, L, C, O,
    sig_r, sig_s,
    atr_sl, atr_period, trail_step, max_rr,
    cooldown, confirm_bars, max_hold_bars,
    cost_per_side,
):
    """基础 ATR + trailing stop 回测 (无反转)"""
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
        eb = sb + confirm_bars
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
        pr = 0.0
        xb = min(eb + max_hold_bars, n) - 1
        exited = False

        for k in range(eb, min(eb + max_hold_bars, n)):
            if side == 0:
                if L[k] <= tsl:
                    pr = max(best_r - trail_step, 0.0) if best_r > 0 else -1.0
                    xb = k
                    exited = True
                    break
                cr = (H[k] - ep) / sd
            else:
                if H[k] >= tsl:
                    pr = max(best_r - trail_step, 0.0) if best_r > 0 else -1.0
                    xb = k
                    exited = True
                    break
                cr = (ep - L[k]) / sd

            if cr > best_r:
                best_r = cr
                if best_r >= trail_step:
                    if side == 0:
                        new_tsl = ep + (best_r - trail_step) * sd
                        if new_tsl > tsl:
                            tsl = new_tsl
                    else:
                        new_tsl = ep - (best_r - trail_step) * sd
                        if new_tsl < tsl:
                            tsl = new_tsl

            if best_r >= max_rr:
                pr = max_rr - trail_step
                xb = k
                exited = True
                break

        if not exited:
            if side == 0:
                pr = (C[xb] - ep) / sd
            else:
                pr = (ep - C[xb]) / sd

        exit_cost_r = ep * cost_per_side / sd
        pr -= exit_cost_r

        last_exit = xb
        out[ntrades] = pr
        ntrades += 1

    return out[:ntrades]


def compute_ema(c, period):
    """计算EMA"""
    ema = np.full(len(c), np.nan)
    ema[period - 1] = np.mean(c[:period])
    alpha = 2.0 / (period + 1)
    for i in range(period, len(c)):
        ema[i] = alpha * c[i] + (1 - alpha) * ema[i - 1]
    return ema


def compute_volume_ma(v, period):
    """计算成交量均线"""
    v_ma = np.full(len(v), np.nan)
    for i in range(period - 1, len(v)):
        v_ma[i] = np.mean(v[i - period + 1:i + 1])
    return v_ma


def symbol_omega_at_bar(precomp, bar_idx, window=80):
    """计算标的在特定bar的omega (使用历史窗口)"""
    omega_arr = precomp["omega"]
    start = max(0, bar_idx - window)
    vals = omega_arr[start:bar_idx+1]
    valid = vals[~np.isnan(vals)]
    if len(valid) == 0:
        return np.nan
    return np.mean(valid)


def bt_v7_golden(
    H, L, C, O, V,
    sig_r, sig_s,
    atr_sl, atr_period, trail_step, max_rr,
    cooldown, confirm_bars, max_hold_bars,
    cost_per_side,
    btc_omega_arr,  # BTC omega 数组
    btc_omega_neutral_low: float = 0.5,
    btc_omega_neutral_high: float = 1.5,
    # V7 新参数
    min_bars_protection: int = 8,  # 入场保护期
    symbol_omega_threshold: float = 2.0,  # 豁免阈值
    precomp: dict = None,  # 标的预计算数据
):
    """
    V7 黄金组合版: ATR + trailing + Smart_Reverse_Exit (V7)
    
    核心逻辑：【强势豁免 + 逆向严审 + 冷却保护】
    
    1. 强势豁免: symbol_omega > 2.0 OR ROI > 100% → 跳过反转
    2. 逆向严审: 只在 Side==LONG 且 BTC_Momentum==DOWN 时触发
    3. 入场保护期: 持仓 < 8 根K线 → 禁止反转平仓
    """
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

    # V7 统计
    reversal_triggers = 0
    reversal_partial_closes = 0
    reversal_full_closes = 0
    tight_sl_only = 0
    exempted_roi_100 = 0
    exempted_symbol_omega = 0
    protected_early = 0
    checked_points = set()  # 记录已检查的点

    for si in range(ns):
        sb = sig_r[si]
        side = sig_s[si]

        eb = sb + confirm_bars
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

        pos_is_long = (side == 0)

        # 获取入场时BTC方向
        btc_om_entry = btc_omega_arr[eb] if eb < len(btc_omega_arr) else np.nan
        
        if np.isnan(btc_om_entry):
            btc_is_long_entry = False
        elif btc_om_entry > btc_omega_neutral_high:
            btc_is_long_entry = True
        elif btc_om_entry < btc_omega_neutral_low:
            btc_is_long_entry = False
        else:
            btc_is_long_entry = None  # FLAT

        best_r = 0.0
        if side == 0:
            tsl = ep - sd
        else:
            tsl = ep + sd

        pr = 0.0
        xb = min(eb + max_hold_bars, n) - 1
        exited = False
        btc_reversal_checked = False

        for k in range(eb, min(eb + max_hold_bars, n)):
            # 硬止损检查
            if side == 0:
                if L[k] <= tsl:
                    pr = max(best_r - trail_step, 0.0) if best_r > 0 else -1.0
                    xb = k
                    exited = True
                    break
                cr = (H[k] - ep) / sd
            else:
                if H[k] >= tsl:
                    pr = max(best_r - trail_step, 0.0) if best_r > 0 else -1.0
                    xb = k
                    exited = True
                    break
                cr = (ep - L[k]) / sd

            if cr > best_r:
                best_r = cr
                if best_r >= trail_step:
                    if side == 0:
                        new_tsl = ep + (best_r - trail_step) * sd
                        if new_tsl > tsl:
                            tsl = new_tsl
                    else:
                        new_tsl = ep - (best_r - trail_step) * sd
                        if new_tsl < tsl:
                            tsl = new_tsl

            # Max R:R cap
            if best_r >= max_rr:
                pr = max_rr - trail_step
                xb = k
                exited = True
                break

            # ===== V7 黄金组合逻辑 =====
            # 只在每个关键ROI点检查一次反转 (避免重复检查)
            check_reversal_this_bar = False
            check_points = [0.8, 1.2]  # 只检查0.8和1.2两个关键点
            
            # 在关键ROI点检查反转
            if not btc_reversal_checked:
                for cp in check_points:
                    if best_r >= cp and (si * 100 + k) not in checked_points:  # 简单去重
                        check_reversal_this_bar = True
                        checked_points.add(si * 100 + k)
                        break
            
            if check_reversal_this_bar:
                # 计算持仓K线数
                bars_since_entry = k - eb
                
                # 【保护期】持仓 < 8 根K线 → 跳过本次检查
                if bars_since_entry < min_bars_protection:
                    protected_early += 1
                else:
                    # 获取当前BTC方向
                    btc_om = btc_omega_arr[k] if k < len(btc_omega_arr) else np.nan
                    
                    if np.isnan(btc_om):
                        pass
                    elif btc_om > btc_omega_neutral_high:
                        btc_is_long = True
                    elif btc_om < btc_omega_neutral_low:
                        btc_is_long = False
                    else:
                        btc_is_long = None
                    
                    # 【逆向严审】只在 Side==LONG 且 BTC momentum==DOWN 时触发
                    # 如果是 Short 仓位且 BTC 涨，不触发
                    if not pos_is_long and btc_is_long:
                        # Short + BTC涨 = 顺势，不触发
                        pass
                    else:
                        # 检查是否是"逆向"
                        position_reversal = (pos_is_long and not btc_is_long) or (not pos_is_long and btc_is_long)
                        
                        if position_reversal:
                            current_r = best_r
                            
                            # 【豁免1】ROI > 100% → 豁免
                            if current_r > 1.0:
                                exempted_roi_100 += 1
                            # 【豁免2】symbol_omega > 2.0 → 豁免
                            elif not np.isnan(symbol_omega_at_bar(precomp, k)) and symbol_omega_at_bar(precomp, k) > symbol_omega_threshold:
                                exempted_symbol_omega += 1
                            else:
                                # 触发反转逻辑
                                reversal_triggers += 1
                                
                                # 改全平为 50% 减仓
                                if current_r > 0.5:
                                    if side == 0:
                                        tsl = ep
                                    else:
                                        tsl = ep
                                    pr = current_r * 0.5 - (ep * cost_per_side / sd) * 0.5
                                    reversal_partial_closes += 1
                                    xb = k
                                    exited = True
                                    break
                                elif current_r > 0:
                                    if side == 0:
                                        tsl = ep
                                    else:
                                        tsl = ep
                                    tight_sl_only += 1
                                else:
                                    pr = current_r * 0.5 - (ep * cost_per_side / sd) * 0.5
                                    reversal_partial_closes += 1
                                    xb = k
                                    exited = True
                                    break
                
                btc_reversal_checked = True

        if not exited:
            if side == 0:
                pr = (C[xb] - ep) / sd
            else:
                pr = (ep - C[xb]) / sd

        exit_cost_r = ep * cost_per_side / sd
        pr -= exit_cost_r

        last_exit = xb
        out[ntrades] = pr
        ntrades += 1

    result = out[:ntrades]
    print(f"\n[V7反转统计] triggers={reversal_triggers}, partial={reversal_partial_closes}, full={reversal_full_closes}, tight_sl={tight_sl_only}, exempt_roi100={exempted_roi_100}, exempt_omega={exempted_symbol_omega}, protected_early={protected_early}")
    return result


def calc_metrics(prs, years=4.0, risk_pct=0.05):
    nt = len(prs)
    if nt == 0:
        return None

    total_R = float(np.sum(prs))
    avg_R = float(np.mean(prs))
    wins = int(np.sum(prs > 0))
    wr = wins / nt

    equity = np.cumsum(prs)
    peak = np.maximum.accumulate(equity)
    dd = peak - equity

    max_dd_R = float(np.max(dd))
    max_cl = 0
    cl = 0
    for p in prs:
        if p <= 0:
            cl += 1
            max_cl = max(max_cl, cl)
        else:
            cl = 0

    ann_pct = (total_R / years) * risk_pct * 100
    dd_pct = max_dd_R * risk_pct * 100
    r_dd = total_R / max_dd_R if max_dd_R > 0 else 0

    return {
        "n_trades": nt,
        "n_yr": nt / years,
        "total_R": total_R,
        "avg_R": avg_R,
        "win_rate": wr,
        "max_dd_R": max_dd_R,
        "max_consec_loss": max_cl,
        "ann_pct": ann_pct,
        "dd_pct": dd_pct,
        "r_dd_ratio": r_dd,
    }


def main():
    parser = argparse.ArgumentParser(description="BTC 反转回测")
    parser.add_argument("--coin", default="DOGE", help="币种")
    parser.add_argument("--reversal", action="store_true", help="只跑反转版本")
    args = parser.parse_args()

    coin = args.coin
    print(f"\n{'='*60}")
    print(f"BTC 反转平仓回测对比")
    print(f"{'='*60}")

    # 加载配置
    cfg = load_config(coin)
    ex = cfg
    sig = cfg.get("signal", {})
    exit_r = cfg.get("exit_rules", {})

    omega_low = sig.get("omega_range", [2.0, 8.0])[0]
    omega_high = sig.get("omega_range", [2.0, 8.0])[1]
    edge_thr = sig.get("edge_threshold", 0.006)
    vol_max = sig.get("volume_ratio_max", 0.5)
    use_kf = sig.get("kappa_direction_filter", True)

    atr_sl = exit_r.get("atr_sl_multiplier", 15.0)
    atr_period = exit_r.get("atr_period", 60)
    trail = exit_r.get("trailing_step", 0.3)
    max_rr = exit_r.get("max_rr", 4.0)
    cooldown = exit_r.get("cooldown_bars", 3)
    confirm = exit_r.get("confirm_bars", 1)
    max_hold = exit_r.get("max_hold_bars", 960)
    cost = ex.get("cost_model", {}).get("total_per_side", 0.0006)

    print(f"\n[参数] Omega=[{omega_low}, {omega_high}), edge={edge_thr}, vol_max={vol_max}")
    print(f"[出场] ATR={atr_sl}, trail={trail}, max_rr={max_rr}, cooldown={cooldown}")
    print(f"[成本] {cost*100:.2f}%/side")

    # 加载数据
    df = load_data(coin)
    print(f"\n[数据] {len(df)} bars, {df['close'].head(1).item():.2f} - {df['close'].tail(1).item():.2f}")

    # 预计算
    print("\n预计算指标...")
    precomp = precompute(df)

    # 生成信号
    print("生成信号...")
    sig_r, sig_s = gen_signals(
        precomp, omega_low, omega_high, vol_max, edge_thr, use_kf
    )
    print(f"[信号] {len(sig_r)} 个")

    # 加载 BTC 数据计算 omega
    print("\n加载BTC数据计算omega...")
    btc_data_file = ROOT / "data" / COIN_MAP["BTC"][1]
    if not btc_data_file.exists():
        raise FileNotFoundError(f"BTC数据不存在: {btc_data_file}")
    btc_df = pl.read_parquet(btc_data_file)
    btc_precomp = precompute(btc_df)
    btc_omega_arr = btc_precomp["omega"]

    print(f"[BTC omega] 计算完成, 范围: {np.nanmin(btc_omega_arr):.2f} - {np.nanmax(btc_omega_arr):.2f}")

    H = precomp["h"]
    L = precomp["lo"]
    C = precomp["c"]
    O = precomp["o"]
    V = precomp["v"]

    now = time.time()

    if args.reversal:
        print(f"\n{'='*60}")
        print("运行 V7 黄金版 (ATR + trailing + BTC反转[豁免+逆向严审+保护期])")
        print(f"{'='*60}")
        prs = bt_v7_golden(
            H, L, C, O, V,
            sig_r, sig_s,
            atr_sl, atr_period, trail, max_rr,
            cooldown, confirm, max_hold,
            cost,
            btc_omega_arr,
            btc_omega_neutral_low=0.5,
            btc_omega_neutral_high=1.5,
            min_bars_protection=8,
            symbol_omega_threshold=3.0,  # 提高到3.0
            precomp=precomp,
        )
    else:
        print(f"\n{'='*60}")
        print("运行 V4 (ATR + trailing, 无反转)")
        print(f"{'='*60}")
        prs = bt_v4_base(
            H, L, C, O,
            sig_r, sig_s,
            atr_sl, atr_period, trail, max_rr,
            cooldown, confirm, max_hold,
            cost,
        )

    m = calc_metrics(prs)

    print(f"\n[耗时] {time.time() - now:.1f}s")
    print(f"\n[结果]")
    print(f"  交易次数: {m['n_trades']}")
    print(f"  年均: {m['n_yr']:.1f}")
    print(f"  总R: {m['total_R']:.2f}")
    print(f"  均R: {m['avg_R']:.4f}")
    print(f"  胜率: {m['win_rate']*100:.1f}%")
    print(f"  年化: {m['ann_pct']:.1f}%")
    print(f"  回撤: {m['dd_pct']:.1f}%")
    print(f"  R/DD: {m['r_dd_ratio']:.1f}")
    print(f"  最大连亏: {m['max_consec_loss']}")


if __name__ == "__main__":
    main()