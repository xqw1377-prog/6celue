"""
V4 回测引擎 — Numba JIT 加速

包含:
  - bt_v4(): V4 出场引擎 (ATR 止损 + trailing stop + 成本内嵌)
  - gen_signals(): κ/Ω 信号生成器
  - precompute(): 指标预计算 (κ, Ω, 4H 极值, 缩量, RVR)
  - calc_metrics(): R-multiple 指标计算

成本模型: fee=0.04%/side + slip=0.02%/side = 0.12% round-trip
"""

from __future__ import annotations

import numpy as np
from numba import njit

from .physics import SingularityPhysics


# ═══════════════════════════════════════════════════
# V4 回测引擎 (含成本)
# ═══════════════════════════════════════════════════
@njit(cache=True)
def bt_v4(
    H, L, C, O,
    sig_r, sig_s,
    atr_sl,          # ATR 止损倍数
    atr_period,       # ATR 周期
    trail_step,       # trailing step (R)
    max_rr,           # 最大 R:R
    cooldown,         # 冷却 K 线数
    confirm_bars,     # 确认 K 线数
    max_hold_bars,    # 最大持仓 K 线数
    cost_per_side,    # 单边成本 (0.0006 = 0.06%)
):
    """
    V4 回测引擎:
    1. ATR 止损: entry ± ATR * atr_sl
    2. Trailing stop: 浮盈 >= trail_step 时拉升止损
    3. Max R:R cap: 浮盈达到 max_rr 时强制平仓
    4. 成本: entry 和 exit 各扣 cost_per_side

    参数:
        H, L, C, O: OHLC 数组
        sig_r: 信号 K 线索引数组
        sig_s: 信号方向 (0=long, 1=short)
        atr_sl: ATR 止损倍数
        atr_period: ATR 计算周期
        trail_step: trailing 触发步长 (R)
        max_rr: 最大 R:R 上限
        cooldown: 冷却期 K 线数
        confirm_bars: 入场确认 K 线数
        max_hold_bars: 最大持仓 K 线数
        cost_per_side: 单边成本比例

    返回:
        pnl_r: R-multiple 收益数组
    """
    n = len(H)

    # ATR 计算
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

        # Entry cost (slippage direction)
        if side == 0:  # long
            ep = ep_raw * (1.0 + cost_per_side)
        else:  # short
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

            # Trailing stop 更新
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

        if not exited:
            if side == 0:
                pr = (C[xb] - ep) / sd
            else:
                pr = (ep - C[xb]) / sd

        # Exit cost
        exit_cost_r = ep * cost_per_side / sd
        pr -= exit_cost_r

        last_exit = xb
        out[ntrades] = pr
        ntrades += 1

    return out[:ntrades]


# ═══════════════════════════════════════════════════
# 信号生成器 (Numba JIT)
# ═══════════════════════════════════════════════════
@njit(cache=True)
def gen_signals(
    omega, is_event, vol_ratio, h_max_4h, l_min_4h,
    kappa_mom5, close,
    omega_low, omega_high, vol_max, edge_thr, use_kappa_filter,
):
    """
    κ/Ω 信号生成:
    1. 排除 RVR 事件 (entity > 3x 均值)
    2. Ω 在 (omega_low, omega_high) 区间
    3. 缩量: vol_ratio < vol_max
    4. 4H 边缘触发: close 在 h_max_4h/l_min_4h 的 edge_thr 边内
    5. (可选) κ 方向过滤: kappa_mom5 与方向一致

    返回:
        rows: 信号 K 线索引
        sides: 0=long, 1=short
    """
    n = len(omega)
    rows = np.empty(n, dtype=np.int64)
    sides = np.empty(n, dtype=np.int64)
    cnt = 0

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
        ah = c_val >= hm * (1.0 - edge_thr)  # 触碰上轨 → short
        al = c_val <= lm * (1.0 + edge_thr)  # 触碰下轨 → long

        if ah:
            if use_kappa_filter:
                km = kappa_mom5[i]
                if not np.isnan(km) and km > 0:
                    continue
            rows[cnt] = i
            sides[cnt] = 1  # short
            cnt += 1
        elif al:
            if use_kappa_filter:
                km = kappa_mom5[i]
                if not np.isnan(km) and km < 0:
                    continue
            rows[cnt] = i
            sides[cnt] = 0  # long
            cnt += 1

    return rows[:cnt], sides[:cnt]


# ═══════════════════════════════════════════════════
# 指标预计算
# ═══════════════════════════════════════════════════
def precompute(df):
    """
    从 OHLCV DataFrame 预计算所有信号层指标:
    - κ (kappa): 480 根位移密度
    - Ω (omega): 实际位移 / 理论位移
    - h_max_4h, l_min_4h: 4H 极值 (shift(1) 无前瞻)
    - vol_ratio: 成交量 / 24H 均量
    - is_event: RVR 事件标记 (entity > 3x 均值)
    - kappa_mom5: κ 动量探针 (5 根短均)

    返回 dict, 包含所有 numpy 数组
    """
    import polars as pl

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

    # 4H 极值 (shift(1): 不含当前根, 无前瞻)
    h_max_4h = np.full(n, np.nan)
    l_min_4h = np.full(n, np.nan)
    for i in range(81, n):
        h_max_4h[i] = np.max(h[i - 80 : i])
        l_min_4h[i] = np.min(lo[i - 80 : i])

    # 24H 均量 (含当前根, 与 logic_alignment 一致)
    vol_cs = np.cumsum(v)
    vol_mean = np.full(n, np.nan)
    for i in range(479, n):
        vol_mean[i] = (vol_cs[i] - (vol_cs[i - 480] if i >= 480 else 0.0)) / 480

    # 24H 实体均值
    ent_cs = np.cumsum(entity)
    ent_mean = np.full(n, np.nan)
    for i in range(479, n):
        ent_mean[i] = (ent_cs[i] - (ent_cs[i - 480] if i >= 480 else 0.0)) / 480

    # RVR 事件: entity > 3x 均值
    is_event = np.zeros(n, dtype=np.bool_)
    for i in range(n):
        if not np.isnan(ent_mean[i]) and ent_mean[i] > 0:
            is_event[i] = entity[i] > ent_mean[i] * 3.0

    # 缩量比
    vol_ratio = np.full(n, np.nan)
    for i in range(n):
        if not np.isnan(vol_mean[i]) and vol_mean[i] > 0:
            vol_ratio[i] = v[i] / vol_mean[i]

    # κ 动量探针: kappa - rolling_mean(kappa, 5)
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


# ═══════════════════════════════════════════════════
# 指标计算
# ═══════════════════════════════════════════════════
def calc_metrics(prs, years, risk_pct=0.05):
    """
    从 R-multiple 收益数组计算完整指标集。

    参数:
        prs: R-multiple 收益数组
        years: 数据年数
        risk_pct: 每笔风险比例 (默认 5%)

    返回 dict:
        n_trades, n_yr, total_R, avg_R, wr, pf,
        max_dd_R, max_cl, ann_pct, dd_pct, r_dd
    """
    nt = len(prs)
    if nt == 0:
        return None

    total_R = float(np.sum(prs))
    avg_R = float(np.mean(prs))
    wins = int(np.sum(prs > 0))
    wr = wins / nt

    # 最大回撤 (R)
    equity = np.cumsum(prs)
    peak = np.maximum.accumulate(equity)
    dd = peak - equity
    max_dd_R = float(np.max(dd))

    # 盈亏比
    gw = float(np.sum(prs[prs > 0]))
    gl = float(np.abs(np.sum(prs[prs < 0])))
    pf = gw / gl if gl > 1e-12 else 999.0

    # 最大连续亏损
    max_cl = 0
    cur_cl = 0
    for j in range(nt):
        if prs[j] < 0:
            cur_cl += 1
            if cur_cl > max_cl:
                max_cl = cur_cl
        else:
            cur_cl = 0

    n_yr = nt / years
    ann_pct = (total_R / years) * risk_pct * 100
    dd_pct = max_dd_R * risk_pct * 100
    r_dd = ann_pct / dd_pct if dd_pct > 0 else 0

    return {
        "n_trades": nt,
        "n_yr": round(n_yr, 1),
        "total_R": round(total_R, 2),
        "avg_R": round(avg_R, 4),
        "wr": round(wr, 4),
        "pf": round(pf, 2),
        "max_dd_R": round(max_dd_R, 2),
        "max_cl": max_cl,
        "ann_pct": round(ann_pct, 1),
        "dd_pct": round(dd_pct, 1),
        "r_dd": round(r_dd, 1),
    }
