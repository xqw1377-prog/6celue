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
import os

from .physics import SingularityPhysics
from .trader import V4LiveTrader, Bar, EventType, Side, BTCDirectionManager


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


@njit(cache=True)
def bt_v4_entrybars(
    H, L, C, O,
    sig_r, entry_r, sig_s,
    atr_sl,
    atr_period,
    trail_step,
    max_rr,
    cooldown,
    max_hold_bars,
    cost_per_side,
):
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
        eb = entry_r[si]
        side = sig_s[si]
        if eb >= n or eb <= last_exit + cooldown:
            continue
        if sb < 0 or sb >= n:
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


@njit(cache=True)
def bt_v4_entrybars_trace(
    H, L, C, O,
    sig_r, entry_r, sig_s,
    atr_sl,
    atr_period,
    trail_step,
    max_rr,
    cooldown,
    max_hold_bars,
    cost_per_side,
):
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
    exec_sig_r = np.empty(ns, dtype=np.int64)
    exec_entry_r = np.empty(ns, dtype=np.int64)
    exec_exit_r = np.empty(ns, dtype=np.int64)
    exec_side = np.empty(ns, dtype=np.int64)
    ntrades = 0
    last_exit = -1

    for si in range(ns):
        sb = sig_r[si]
        eb = entry_r[si]
        side = sig_s[si]
        if eb >= n or eb <= last_exit + cooldown:
            continue
        if sb < 0 or sb >= n:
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
        exec_sig_r[ntrades] = sb
        exec_entry_r[ntrades] = eb
        exec_exit_r[ntrades] = xb
        exec_side[ntrades] = side
        ntrades += 1

    return (
        out[:ntrades],
        exec_sig_r[:ntrades],
        exec_entry_r[:ntrades],
        exec_exit_r[:ntrades],
        exec_side[:ntrades],
    )


def bt_v4_trader_parity(df, config_path: str, sig_r, sig_s, coin: str = ""):
    prs, _ = bt_v4_trader_parity_trace(df, config_path, sig_r, sig_s, coin=coin)
    return prs


def bt_v4_trader_parity_trace(df, config_path: str, sig_r, sig_s, coin: str = ""):
    trader = V4LiveTrader.from_config(config_path, coin=coin)
    prs: list[float] = []
    trades: list[dict[str, float | int | str]] = []
    signal_by_bar = {int(sig_r[i]): int(sig_s[i]) for i in range(len(sig_r))}
    open_state: dict[str, float | int | str] | None = None
    for row in df.iter_rows(named=True):
        bar = Bar(
            timestamp=int(row["timestamp"]),
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row["volume"]),
        )
        trader._bar_idx += 1
        trader._cur_price = bar.close
        trader._cur_volume = bar.volume
        trader._update_trend_history(bar)
        trader._update_ema(bar.close)
        trader._update_indicators(bar)
        trader._update_shadow_decision_chain(bar)
        if str(trader.coin or "").upper() == "BTC":
            try:
                BTCDirectionManager.update_position("NONE")
                BTCDirectionManager.update(
                    omega=float(trader._cur_omega) if not np.isnan(trader._cur_omega) else 0.0,
                    vol_ratio=float(trader._cur_vol_ratio) if not np.isnan(trader._cur_vol_ratio) else 0.0,
                    price=float(trader._cur_price or 0.0),
                    turnover_3m=float(getattr(trader, "_cur_turnover_3m", 0.0) or 0.0),
                    h_max_4h=float(getattr(trader, "_cur_h_max_4h", 0.0) or 0.0),
                    l_min_4h=float(getattr(trader, "_cur_l_min_4h", 0.0) or 0.0),
                    ema_200=float(getattr(trader, "_ema_200", 0.0) or 0.0),
                    ema_50=float(getattr(trader, "_ema_50", 0.0) or 0.0),
                    timestamp=float(int(row["timestamp"])) / 1000.0,
                )
            except Exception:
                pass

        events: list = []
        if trader._position is not None:
            events.extend(trader._manage_position(bar))

        if trader._pending_signal_bar >= 0 and trader._bar_idx == trader._pending_signal_bar + trader.confirm_bars:
            open_evt = trader._try_open(bar)
            if open_evt:
                events.append(open_evt)
                trader.confirm_open_filled(entry_time=float(int(row["timestamp"])) / 1000.0, quantity=1.0)
                if trader._position is not None:
                    events.extend(trader._manage_position(bar))
            trader._pending_signal_bar = -1
            trader._pending_signal_side = None

        sig_side_raw = signal_by_bar.get(int(trader._bar_idx))
        if trader._position is None and trader._pending_signal_bar < 0 and sig_side_raw is not None:
            side = Side.LONG if int(sig_side_raw) == 0 else Side.SHORT
            if trader.confirm_bars == 0:
                open_evt = trader._try_open(bar, side)
                if open_evt:
                    events.append(open_evt)
                    trader.confirm_open_filled(entry_time=float(int(row["timestamp"])) / 1000.0, quantity=1.0)
                    if trader._position is not None:
                        events.extend(trader._manage_position(bar))
            else:
                trader._pending_signal_bar = trader._bar_idx
                trader._pending_signal_side = side

        confirmed_this_bar = False
        for evt in events:
            if evt.event in {EventType.OPEN_LONG, EventType.OPEN_SHORT}:
                if not confirmed_this_bar:
                    open_state = {
                        "side": "LONG" if evt.event == EventType.OPEN_LONG else "SHORT",
                        "signal_ts": int(row["timestamp"]),
                        "entry_ts": int(row["timestamp"]),
                        "entry_price": float(getattr(evt, "entry_price", 0.0) or 0.0),
                        "stop_loss": float(getattr(evt, "stop_loss", 0.0) or 0.0),
                        "risk_distance": float(getattr(evt, "risk_distance", 0.0) or 0.0),
                    }
                    confirmed_this_bar = True
            elif evt.event in {
                EventType.CLOSE_STOP,
                EventType.CLOSE_TRAIL,
                EventType.CLOSE_MAX_RR,
                EventType.CLOSE_TIMEOUT,
                EventType.CLOSE_DRAWDOWN_TP,
                EventType.CLOSE_BTC_REVERSAL,
                EventType.CLOSE_LOGIC_KILL,
                EventType.CLOSE_TIME_DECAY,
                EventType.REDUCE_PRINCIPAL_OUT,
                EventType.REDUCE_BTC_REVERSAL,
            }:
                pnl_r = float(getattr(evt, "pnl_r", 0.0) or 0.0)
                prs.append(pnl_r)
                trades.append(
                    {
                        "coin": str(coin or "").upper(),
                        "side": str((open_state or {}).get("side") or ""),
                        "signal_ts": int((open_state or {}).get("signal_ts") or row["timestamp"]),
                        "entry_ts": int((open_state or {}).get("entry_ts") or row["timestamp"]),
                        "exit_ts": int(row["timestamp"]),
                        "entry_price": float((open_state or {}).get("entry_price") or getattr(evt, "entry_price", 0.0) or 0.0),
                        "exit_price": float(getattr(evt, "close_price", 0.0) or 0.0),
                        "stop_loss": float((open_state or {}).get("stop_loss") or getattr(evt, "stop_loss", 0.0) or 0.0),
                        "risk_distance": float((open_state or {}).get("risk_distance") or getattr(evt, "risk_distance", 0.0) or 0.0),
                        "event": str(getattr(evt.event, "value", evt.event) or ""),
                        "close_ratio": float(getattr(evt, "close_ratio", 1.0) or 1.0),
                        "pnl_r": pnl_r,
                    }
                )
                if float(getattr(evt, "close_ratio", 1.0) or 1.0) >= 0.999:
                    open_state = None
    return np.asarray(prs, dtype=np.float64), trades


@njit(cache=True)
def bt_v4_entrybars_trace_atr(
    H, L, C, O,
    atr,
    sig_r, entry_r, sig_s,
    atr_sl,
    trail_step,
    max_rr,
    cooldown,
    max_hold_bars,
    cost_per_side,
):
    n = len(H)

    ns = len(sig_r)
    out = np.empty(ns)
    exec_sig_r = np.empty(ns, dtype=np.int64)
    exec_entry_r = np.empty(ns, dtype=np.int64)
    exec_exit_r = np.empty(ns, dtype=np.int64)
    exec_side = np.empty(ns, dtype=np.int64)
    ntrades = 0
    last_exit = -1

    for si in range(ns):
        sb = sig_r[si]
        eb = entry_r[si]
        side = sig_s[si]
        if eb >= n or eb <= last_exit + cooldown:
            continue
        if sb < 0 or sb >= n:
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
        exec_sig_r[ntrades] = sb
        exec_entry_r[ntrades] = eb
        exec_exit_r[ntrades] = xb
        exec_side[ntrades] = side
        ntrades += 1

    return (
        out[:ntrades],
        exec_sig_r[:ntrades],
        exec_entry_r[:ntrades],
        exec_exit_r[:ntrades],
        exec_side[:ntrades],
    )


@njit(cache=True)
def bt_v4_entrybars_trace_typed(
    H, L, C, O,
    sig_r, entry_r, sig_s, sig_t,
    atr_sl,
    atr_period,
    trail_step,
    max_rr,
    cooldown,
    max_hold_bars_rev,
    max_hold_bars_trend,
    cost_per_side,
):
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
    exec_sig_r = np.empty(ns, dtype=np.int64)
    exec_entry_r = np.empty(ns, dtype=np.int64)
    exec_exit_r = np.empty(ns, dtype=np.int64)
    exec_side = np.empty(ns, dtype=np.int64)
    exec_type = np.empty(ns, dtype=np.int8)
    ntrades = 0
    last_exit = -1

    for si in range(ns):
        sb = sig_r[si]
        eb = entry_r[si]
        side = sig_s[si]
        tp = sig_t[si]
        if eb >= n or eb <= last_exit + cooldown:
            continue
        if sb < 0 or sb >= n:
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
        mh = max_hold_bars_trend if tp == 1 else max_hold_bars_rev
        xb = min(eb + mh, n) - 1
        exited = False

        for k in range(eb, min(eb + mh, n)):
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
        exec_sig_r[ntrades] = sb
        exec_entry_r[ntrades] = eb
        exec_exit_r[ntrades] = xb
        exec_side[ntrades] = side
        exec_type[ntrades] = tp
        ntrades += 1

    return (
        out[:ntrades],
        exec_sig_r[:ntrades],
        exec_entry_r[:ntrades],
        exec_exit_r[:ntrades],
        exec_side[:ntrades],
        exec_type[:ntrades],
    )


@njit(cache=True)
def bt_v4_entrybars_trace_typed_atr(
    H, L, C, O,
    atr,
    sig_r, entry_r, sig_s, sig_t,
    atr_sl,
    trail_step,
    max_rr,
    cooldown,
    max_hold_bars_rev,
    max_hold_bars_trend,
    cost_per_side,
):
    n = len(H)

    ns = len(sig_r)
    out = np.empty(ns)
    exec_sig_r = np.empty(ns, dtype=np.int64)
    exec_entry_r = np.empty(ns, dtype=np.int64)
    exec_exit_r = np.empty(ns, dtype=np.int64)
    exec_side = np.empty(ns, dtype=np.int64)
    exec_type = np.empty(ns, dtype=np.int8)
    ntrades = 0
    last_exit = -1

    for si in range(ns):
        sb = sig_r[si]
        eb = entry_r[si]
        side = sig_s[si]
        tp = sig_t[si]
        if eb >= n or eb <= last_exit + cooldown:
            continue
        if sb < 0 or sb >= n:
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
        mh = max_hold_bars_trend if tp == 1 else max_hold_bars_rev
        xb = min(eb + mh, n) - 1
        exited = False

        for k in range(eb, min(eb + mh, n)):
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
        exec_sig_r[ntrades] = sb
        exec_entry_r[ntrades] = eb
        exec_exit_r[ntrades] = xb
        exec_side[ntrades] = side
        exec_type[ntrades] = tp
        ntrades += 1

    return (
        out[:ntrades],
        exec_sig_r[:ntrades],
        exec_entry_r[:ntrades],
        exec_exit_r[:ntrades],
        exec_side[:ntrades],
        exec_type[:ntrades],
    )


@njit(cache=True)
def bt_v4_entrybars_trace_typed_regime_exit(
    H, L, C, O,
    sig_r, entry_r, sig_s, sig_t,
    atr_sl,
    atr_period,
    trail_step,
    max_rr,
    cooldown,
    max_hold_bars_rev,
    max_hold_bars_trend,
    cost_per_side,
    regime,
    btc_master,
    reversal_fail_bars,
    reversal_fail_r,
    reversal_fail_atr_mult,
    reversal_fail_on_regime_flip,
    reversal_fail_requires_trend,
    reversal_fail_mode,
):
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
    exec_sig_r = np.empty(ns, dtype=np.int64)
    exec_entry_r = np.empty(ns, dtype=np.int64)
    exec_exit_r = np.empty(ns, dtype=np.int64)
    exec_side = np.empty(ns, dtype=np.int64)
    exec_type = np.empty(ns, dtype=np.int8)
    ntrades = 0
    last_exit = -1

    fail_bars = max(0, int(reversal_fail_bars))
    fail_r = max(0.0, float(reversal_fail_r))
    use_fail_r = fail_r > 1e-12
    fail_atr = max(0.0, float(reversal_fail_atr_mult))
    use_fail_atr = fail_bars > 0 and fail_atr > 1e-12
    use_flip = int(reversal_fail_on_regime_flip) != 0
    fail_need_trend = int(reversal_fail_requires_trend) != 0
    fail_mode = int(reversal_fail_mode)

    for si in range(ns):
        sb = sig_r[si]
        eb = entry_r[si]
        side = sig_s[si]
        tp = sig_t[si]
        if eb >= n or eb <= last_exit + cooldown:
            continue
        if sb < 0 or sb >= n:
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
        mh = max_hold_bars_trend if tp == 1 else max_hold_bars_rev
        xb = min(eb + mh, n) - 1
        exited = False

        for k in range(eb, min(eb + mh, n)):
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

            if tp == 0:
                if fail_mode == 1:
                    if use_flip and fail_bars > 0 and (k - eb + 1) <= fail_bars and (not fail_need_trend or regime[k] != 0):
                        rg = regime[k]
                        flip = (rg == -1) if side == 0 else (rg == 1)
                        if flip:
                            ok = True
                            if use_fail_atr:
                                thr = atr[sb] * fail_atr
                                if thr > 0:
                                    if side == 0:
                                        ok = (ep - C[k]) >= thr
                                    else:
                                        ok = (C[k] - ep) >= thr
                            if ok and use_fail_r:
                                ok = ((ep - C[k]) / sd) >= fail_r if side == 0 else ((C[k] - ep) / sd) >= fail_r
                            if ok:
                                if side == 0:
                                    pr = (C[k] - ep) / sd
                                else:
                                    pr = (ep - C[k]) / sd
                                xb = k
                                exited = True
                                break
                else:
                    if use_fail_atr and (k - eb + 1) <= fail_bars and (not fail_need_trend or regime[k] != 0):
                        thr = atr[sb] * fail_atr
                        if thr > 0:
                            if side == 0:
                                if C[k] <= ep - thr:
                                    pr = (C[k] - ep) / sd
                                    xb = k
                                    exited = True
                                    break
                            else:
                                if C[k] >= ep + thr:
                                    pr = (ep - C[k]) / sd
                                    xb = k
                                    exited = True
                                    break
                    if fail_bars > 0 and use_fail_r and (k - eb + 1) >= fail_bars and best_r < fail_r and (not fail_need_trend or regime[k] != 0):
                        if side == 0:
                            pr = (C[k] - ep) / sd
                        else:
                            pr = (ep - C[k]) / sd
                        xb = k
                        exited = True
                        break
                    if use_flip:
                        rg = regime[k]
                        flip = (rg == -1) if side == 0 else (rg == 1)
                        if flip:
                            if side == 0:
                                pr = (C[k] - ep) / sd
                            else:
                                pr = (ep - C[k]) / sd
                            xb = k
                            exited = True
                            break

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
        exec_sig_r[ntrades] = sb
        exec_entry_r[ntrades] = eb
        exec_exit_r[ntrades] = xb
        exec_side[ntrades] = side
        exec_type[ntrades] = tp
        ntrades += 1

    return (
        out[:ntrades],
        exec_sig_r[:ntrades],
        exec_entry_r[:ntrades],
        exec_exit_r[:ntrades],
        exec_side[:ntrades],
        exec_type[:ntrades],
    )


# ═══════════════════════════════════════════════════
# 信号生成器 (Numba JIT)
# ═══════════════════════════════════════════════════
@njit(cache=True)
def gen_edge_touch_signals(
    h_max_4h, l_min_4h, close, edge_thr,
):
    n = len(close)
    rows = np.empty(n, dtype=np.int64)
    sides = np.empty(n, dtype=np.int64)
    cnt = 0

    for i in range(n):
        hm = h_max_4h[i]
        lm = l_min_4h[i]
        if np.isnan(hm) or np.isnan(lm) or hm <= 0 or lm <= 0:
            continue

        c_val = close[i]
        ah = c_val >= hm * (1.0 - edge_thr)
        al = c_val <= lm * (1.0 + edge_thr)

        if ah:
            rows[cnt] = i
            sides[cnt] = 1
            cnt += 1
        elif al:
            rows[cnt] = i
            sides[cnt] = 0
            cnt += 1

    return rows[:cnt], sides[:cnt]


@njit(cache=True)
def gen_signals(
    omega, is_event, vol_ratio, h_max_4h, l_min_4h,
    kappa_mom5, close, adx, pdi, mdi,
    omega_low, omega_high, vol_max, edge_thr, use_kappa_filter, use_adx_filter, adx_threshold,
):
    """
    κ/Ω 信号生成:
    1. 排除 RVR 事件 (entity > 3x 均值)
    2. Ω 在 (omega_low, omega_high) 区间
    3. 缩量: vol_ratio < vol_max
    4. 4H 边缘触发: close 在 h_max_4h/l_min_4h 的 edge_thr 边内
    5. (可选) κ 方向过滤: kappa_mom5 与方向一致
    6. (可选) ADX 趋势强度过滤: ADX > threshold 且方向 DI 占优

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

        # ADX 趋势强度过滤
        if use_adx_filter:
            ax = adx[i]
            pd = pdi[i]
            md = mdi[i]
            if np.isnan(ax) or np.isnan(pd) or np.isnan(md):
                continue
            if not (ax > adx_threshold):
                continue

        hm = h_max_4h[i]
        lm = l_min_4h[i]
        if np.isnan(hm) or np.isnan(lm) or hm <= 0 or lm <= 0:
            continue

        c_val = close[i]
        ah = c_val >= hm * (1.0 - edge_thr)  # 触碰上轨 → short
        al = c_val <= lm * (1.0 + edge_thr)  # 触碰下轨 → long

        if ah:
            # Short 信号 - 多空对称，过滤器不区分方向
            if use_kappa_filter:
                km = kappa_mom5[i]
                if not np.isnan(km) and km > 0:
                    continue
            rows[cnt] = i
            sides[cnt] = 1  # short
            cnt += 1
        elif al:
            # Long 信号 - 多空对称，过滤器不区分方向
            if use_kappa_filter:
                km = kappa_mom5[i]
                if not np.isnan(km) and km < 0:
                    continue
            rows[cnt] = i
            sides[cnt] = 0  # long
            cnt += 1

    return rows[:cnt], sides[:cnt]


@njit(cache=True)
def filter_signals_post_vpe(
    sig_r, sig_s,
    omega, is_event, vol_ratio, kappa_mom5, adx, pdi, mdi,
    omega_low, omega_high, vol_max, use_kappa_filter, use_adx_filter, adx_threshold,
):
    ns = len(sig_r)
    rows = np.empty(ns, dtype=np.int64)
    sides = np.empty(ns, dtype=np.int64)
    cnt = 0

    for j in range(ns):
        i = sig_r[j]
        side = sig_s[j]
        if i < 0 or i >= len(omega):
            continue
        if is_event[i]:
            continue
        om = omega[i]
        if omega_low > 0.0:
            if np.isnan(om) or om <= omega_low:
                continue
        if omega_high < 900.0:
            if np.isnan(om) or om >= omega_high:
                continue
        vr = vol_ratio[i]
        if np.isnan(vr) or vr >= vol_max:
            continue
        if use_adx_filter:
            ax = adx[i]
            pd = pdi[i]
            md = mdi[i]
            if np.isnan(ax) or np.isnan(pd) or np.isnan(md):
                continue
            if not (ax > adx_threshold):
                continue
        if use_kappa_filter:
            km = kappa_mom5[i]
            if side == 1:
                if not np.isnan(km) and km > 0:
                    continue
            else:
                if not np.isnan(km) and km < 0:
                    continue
        rows[cnt] = i
        sides[cnt] = side
        cnt += 1

    return rows[:cnt], sides[:cnt]


def vpe_filter_signals(
    o: np.ndarray,
    h: np.ndarray,
    lo: np.ndarray,
    c: np.ndarray,
    v: np.ndarray,
    regime: np.ndarray,
    sig_r: np.ndarray,
    sig_s: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, dict]:
    enabled = bool(int(os.environ.get("VPE_DECISION_ENABLE", "1") or 1))
    if not enabled:
        return sig_r, sig_s, {"enabled": 0, "input_signals": int(len(sig_r)), "kept_signals": int(len(sig_r))}

    dyn_enable = bool(int(os.environ.get("VPE_DYNAMIC_THRESH_ENABLE", "0") or 0))
    dyn_trend_p = float(os.environ.get("VPE_DYNAMIC_TREND_PCTL", "90") or 90)
    dyn_rev_enable = bool(int(os.environ.get("VPE_DYNAMIC_REV_ENABLE", "0") or 0))
    dyn_rev_v_p = float(os.environ.get("VPE_DYNAMIC_REV_V_PCTL", "75") or 75)
    dyn_rev_vmax_p = float(os.environ.get("VPE_DYNAMIC_REV_VMAX_PCTL", "25") or 25)

    w24 = int(float(os.environ.get("VPE_BASELINE_WINDOW", "480") or 480))
    w20 = int(float(os.environ.get("VOLUME_SURGE_WINDOW", "20") or 20))
    surge_factor = float(os.environ.get("VOLUME_SURGE_FACTOR", "2.5") or 2.5)
    surge_consec_req = int(float(os.environ.get("VOLUME_SURGE_CONSEC", "1") or 1))
    surge_firewall = bool(int(os.environ.get("VOLUME_SURGE_FIREWALL", "1") or 1))

    v_rev_min = float(os.environ.get("VPE_V_REV_MIN", "1.2") or 1.2)
    v_rev_max = float(os.environ.get("VPE_V_REV_MAX", "0.75") or 0.75)
    k_rev_max = float(os.environ.get("VPE_K_REV_MAX", "0.8") or 0.8)
    e_rev_max = float(os.environ.get("VPE_E_REV_MAX", "0.8") or 0.8)
    k_trend_min = float(os.environ.get("VPE_K_TREND_MIN", "1.4") or 1.4)
    e_trend_min = float(os.environ.get("VPE_E_TREND_MIN", "1.4") or 1.4)
    v_vac_max = float(os.environ.get("VPE_V_VAC_MAX", "0.7") or 0.7)
    k_vac_min = float(os.environ.get("VPE_K_VAC_MIN", "1.5") or 1.5)
    e_vac_min = float(os.environ.get("VPE_E_VAC_MIN", "1.5") or 1.5)
    vacuum_enabled = bool(int(os.environ.get("VPE_VACUUM_ENABLE", "1") or 1))
    directional_required = bool(int(os.environ.get("VPE_DIRECTIONAL_REQUIRED", "1") or 1))
    wick_wall_ratio = float(os.environ.get("VPE_WICK_WALL_RATIO", "0.45") or 0.45)
    recheck_enabled = bool(int(os.environ.get("VPE_RECHECK_ENABLE", "0") or 0))
    recheck_window_bars = int(float(os.environ.get("VPE_RECHECK_WINDOW_BARS", "40") or 40))
    decay_lookback = int(float(os.environ.get("VPE_RECHECK_PEAK_LOOKBACK", "6") or 6))
    decay_ratio_max = float(os.environ.get("VPE_RECHECK_DECAY_RATIO_MAX", "0.72") or 0.72)
    slope_bars = int(float(os.environ.get("VPE_RECHECK_SLOPE_BARS", "2") or 2))
    touch_window = int(float(os.environ.get("VPE_TOUCH_WINDOW", "6") or 6))
    touch_min_count = int(float(os.environ.get("VPE_TOUCH_MIN_COUNT", "2") or 2))
    stall_k_max = float(os.environ.get("VPE_RECHECK_STALL_K_MAX", "0.9") or 0.9)
    stall_v_min = float(os.environ.get("VPE_RECHECK_STALL_V_MIN", "1.1") or 1.1)
    regime_rev_range_mult = float(os.environ.get("VPE_REGIME_REV_RANGE_MULT", "0.95") or 0.95)
    regime_rev_trend_mult = float(os.environ.get("VPE_REGIME_REV_TREND_MULT", "1.10") or 1.10)
    regime_rev_exhaust_mult = float(os.environ.get("VPE_REGIME_REV_EXHAUST_MULT", "0.95") or 0.95)
    regime_trend_range_mult = float(os.environ.get("VPE_REGIME_TREND_RANGE_MULT", "1.05") or 1.05)
    regime_trend_trend_mult = float(os.environ.get("VPE_REGIME_TREND_TREND_MULT", "0.95") or 0.95)
    regime_trend_exhaust_mult = float(os.environ.get("VPE_REGIME_TREND_EXHAUST_MULT", "1.05") or 1.05)
    fallback_keep_enabled = bool(int(os.environ.get("VPE_FALLBACK_KEEP_ENABLE", "1") or 1))

    n = len(c)
    if n == 0 or len(sig_r) == 0:
        return sig_r, sig_s, {"enabled": 1, "input_signals": int(len(sig_r)), "kept_signals": int(len(sig_r))}

    stats = {
        "enabled": 1,
        "dyn_enabled": int(dyn_enable),
        "dyn_trend_pctl": float(dyn_trend_p),
        "dyn_rev_enabled": int(dyn_rev_enable),
        "dyn_rev_v_pctl": float(dyn_rev_v_p),
        "dyn_rev_vmax_pctl": float(dyn_rev_vmax_p),
        "fallback_keep_enabled": int(fallback_keep_enabled),
        "input_signals": int(len(sig_r)),
        "kept_signals": 0,
        "early_keep_not_ready": 0,
        "wall_hit_keep": 0,
        "short_wall_hit_keep": 0,
        "long_wall_hit_keep": 0,
        "trend_push_block": 0,
        "short_trend_push_block": 0,
        "long_trend_push_block": 0,
        "exhaustion_rearm_keep": 0,
        "short_exhaustion_rearm_keep": 0,
        "long_exhaustion_rearm_keep": 0,
        "recheck_arm": 0,
        "short_recheck_arm": 0,
        "long_recheck_arm": 0,
        "recheck_keep": 0,
        "short_recheck_keep": 0,
        "long_recheck_keep": 0,
        "recheck_block": 0,
        "short_recheck_block": 0,
        "long_recheck_block": 0,
        "vacuum_wait_block": 0,
        "short_vacuum_wait_block": 0,
        "long_vacuum_wait_block": 0,
        "fallback_keep": 0,
        "short_fallback_keep": 0,
        "long_fallback_keep": 0,
        "fallback_drop": 0,
        "short_fallback_drop": 0,
        "long_fallback_drop": 0,
        "regime_range": 0,
        "regime_trend": 0,
        "regime_exhaustion": 0,
    }
    probe_all_v: list[float] = []
    probe_all_k: list[float] = []
    probe_all_e: list[float] = []
    probe_short_v: list[float] = []
    probe_short_k: list[float] = []
    probe_short_e: list[float] = []
    probe_long_v: list[float] = []
    probe_long_k: list[float] = []
    probe_long_e: list[float] = []
    probe_range_v: list[float] = []
    probe_range_k: list[float] = []
    probe_range_e: list[float] = []
    probe_trend_v: list[float] = []
    probe_trend_k: list[float] = []
    probe_trend_e: list[float] = []
    probe_exhaust_v: list[float] = []
    probe_exhaust_k: list[float] = []
    probe_exhaust_e: list[float] = []

    def _quantiles(values: list[float]) -> dict:
        if not values:
            return {"count": 0, "p50": 0.0, "p75": 0.0, "p90": 0.0, "p95": 0.0}
        arr = np.asarray(values, dtype=np.float64)
        return {
            "count": int(arr.size),
            "p50": float(np.percentile(arr, 50)),
            "p75": float(np.percentile(arr, 75)),
            "p90": float(np.percentile(arr, 90)),
            "p95": float(np.percentile(arr, 95)),
        }

    w24 = max(60, min(2000, int(w24)))
    w20 = max(5, min(200, int(w20)))

    turnover = v * c
    disp = np.abs(c - o)
    full_range = np.maximum(h - lo, 1e-12)
    upper_wick = h - np.maximum(o, c)
    lower_wick = np.minimum(o, c) - lo
    upper_wick_ratio = np.clip(upper_wick / full_range, 0.0, 1.0)
    lower_wick_ratio = np.clip(lower_wick / full_range, 0.0, 1.0)
    eff = np.zeros(n, dtype=np.float64)
    mask = turnover > 0
    eff[mask] = disp[mask] / turnover[mask]

    cs_turn = np.cumsum(turnover)
    cs_disp = np.cumsum(disp)
    cs_eff = np.cumsum(eff)
    v_ratio_arr = np.zeros(n, dtype=np.float64)
    k_ratio_arr = np.zeros(n, dtype=np.float64)
    e_ratio_arr = np.zeros(n, dtype=np.float64)

    cs_turn20 = np.cumsum(turnover)

    consec = np.zeros(n, dtype=np.int64)
    rr20 = np.zeros(n, dtype=np.float64)
    for i in range(n):
        if i >= w20:
            base_sum = cs_turn20[i - 1] - (cs_turn20[i - w20 - 1] if i - w20 - 1 >= 0 else 0.0)
            base_mean = base_sum / w20 if w20 > 0 else 0.0
            cur = float(turnover[i] or 0.0)
            ratio = cur / base_mean if base_mean > 0 else 0.0
            rr20[i] = ratio
            if surge_factor > 0 and ratio >= surge_factor:
                consec[i] = consec[i - 1] + 1 if i > 0 else 1
            else:
                consec[i] = 0

        if i >= w24 and i > 0:
            prev_idx = i - 1
            start_prev = i - w24
            start_prev_cs = start_prev - 1
            base_turn = cs_turn[start_prev_cs] if start_prev_cs >= 0 else 0.0
            base_disp = cs_disp[start_prev_cs] if start_prev_cs >= 0 else 0.0
            base_effv = cs_eff[start_prev_cs] if start_prev_cs >= 0 else 0.0
            sum_turn = cs_turn[prev_idx] - base_turn
            sum_disp = cs_disp[prev_idx] - base_disp
            sum_effv = cs_eff[prev_idx] - base_effv
            m_turn = sum_turn / w24 if w24 > 0 else 0.0
            m_disp = sum_disp / w24 if w24 > 0 else 0.0
            m_eff = sum_effv / w24 if w24 > 0 else 0.0
            v_ratio_arr[i] = (float(turnover[i]) / m_turn) if m_turn > 0 else 0.0
            k_ratio_arr[i] = (float(disp[i]) / m_disp) if m_disp > 0 else 0.0
            e_ratio_arr[i] = (float(eff[i]) / m_eff) if m_eff > 0 else 0.0

    if dyn_enable:
        dyn_k: list[float] = []
        dyn_e: list[float] = []
        for j in range(len(sig_r)):
            i = int(sig_r[j])
            if i < w24 or i <= 0:
                continue
            kv = float(k_ratio_arr[i])
            ev = float(e_ratio_arr[i])
            if np.isfinite(kv) and np.isfinite(ev) and kv > 0 and ev > 0:
                dyn_k.append(kv)
                dyn_e.append(ev)
        if dyn_k:
            k_trend_min = float(np.percentile(np.asarray(dyn_k, dtype=np.float64), dyn_trend_p))
        if dyn_e:
            e_trend_min = float(np.percentile(np.asarray(dyn_e, dtype=np.float64), dyn_trend_p))
        stats["dyn_k_trend_min"] = float(k_trend_min)
        stats["dyn_e_trend_min"] = float(e_trend_min)

    if dyn_rev_enable:
        dyn_v: list[float] = []
        for j in range(len(sig_r)):
            i = int(sig_r[j])
            if i < w24 or i <= 0:
                continue
            vv = float(v_ratio_arr[i])
            if np.isfinite(vv) and vv > 0:
                dyn_v.append(vv)
        if dyn_v:
            v_rev_min = float(np.percentile(np.asarray(dyn_v, dtype=np.float64), dyn_rev_v_p))
            v_rev_max = float(np.percentile(np.asarray(dyn_v, dtype=np.float64), dyn_rev_vmax_p))
        stats["dyn_v_rev_min"] = float(v_rev_min)
        stats["dyn_v_rev_max"] = float(v_rev_max)

    keep_r: list[int] = []
    keep_s: list[int] = []
    last_recheck_arm_short_i = -10**9
    last_recheck_arm_long_i = -10**9
    for j in range(len(sig_r)):
        i = int(sig_r[j])
        if i < w24 or i <= 0:
            keep_r.append(i)
            keep_s.append(int(sig_s[j]))
            stats["early_keep_not_ready"] += 1
            continue

        v_ratio = float(v_ratio_arr[i])
        k_ratio = float(k_ratio_arr[i])
        e_ratio = float(e_ratio_arr[i])
        probe_all_v.append(v_ratio)
        probe_all_k.append(k_ratio)
        probe_all_e.append(e_ratio)

        is_up_bar = bool(c[i] >= o[i] and c[i] >= c[i - 1])
        is_down_bar = bool(c[i] <= o[i] and c[i] <= c[i - 1])
        surge_active = bool(surge_firewall and rr20[i] >= surge_factor and consec[i] >= surge_consec_req)
        directional_high = (not directional_required) or is_up_bar
        directional_low = (not directional_required) or is_down_bar

        peak_start = max(0, i - decay_lookback)
        prev_peak_rr20 = float(np.max(rr20[peak_start:i])) if i > peak_start else 0.0
        decay_ratio = (rr20[i] / prev_peak_rr20) if prev_peak_rr20 > 0 else 1.0

        slope_start = max(0, i - slope_bars)
        e_slope_down = i > slope_start and bool(np.all(np.diff(e_ratio_arr[slope_start:i + 1]) < 0))
        k_slope_down = i > slope_start and bool(np.all(np.diff(k_ratio_arr[slope_start:i + 1]) < 0))

        touch_start = max(0, j - touch_window + 1)
        same_side_touch_count = 0
        for k in range(touch_start, j + 1):
            if int(sig_s[k]) == int(sig_s[j]):
                same_side_touch_count += 1

        upper_wall_hit = upper_wick_ratio[i] >= wick_wall_ratio
        lower_wall_hit = lower_wick_ratio[i] >= wick_wall_ratio
        stalled_high = same_side_touch_count >= touch_min_count and k_ratio <= stall_k_max and v_ratio >= stall_v_min
        stalled_low = same_side_touch_count >= touch_min_count and k_ratio <= stall_k_max and v_ratio >= stall_v_min
        exhaustion_high = bool(recheck_enabled and decay_ratio <= decay_ratio_max and (e_slope_down or k_slope_down or upper_wall_hit or stalled_high))
        exhaustion_low = bool(recheck_enabled and decay_ratio <= decay_ratio_max and (e_slope_down or k_slope_down or lower_wall_hit or stalled_low))
        regime_state = int(regime[i]) if i < len(regime) else 0
        if regime_state == 1:
            stats["regime_trend"] += 1
            probe_trend_v.append(v_ratio)
            probe_trend_k.append(k_ratio)
            probe_trend_e.append(e_ratio)
        elif regime_state == 2:
            stats["regime_exhaustion"] += 1
            probe_exhaust_v.append(v_ratio)
            probe_exhaust_k.append(k_ratio)
            probe_exhaust_e.append(e_ratio)
        else:
            stats["regime_range"] += 1
            probe_range_v.append(v_ratio)
            probe_range_k.append(k_ratio)
            probe_range_e.append(e_ratio)
        if regime_state == 1:
            rev_v_min = v_rev_min * regime_rev_trend_mult
            rev_v_max = v_rev_max / regime_rev_trend_mult
            rev_k_max = k_rev_max / regime_rev_trend_mult
            rev_e_max = e_rev_max / regime_rev_trend_mult
            trend_k_min = k_trend_min * regime_trend_trend_mult
            trend_e_min = e_trend_min * regime_trend_trend_mult
        elif regime_state == 2:
            rev_v_min = v_rev_min * regime_rev_exhaust_mult
            rev_v_max = v_rev_max / regime_rev_exhaust_mult
            rev_k_max = k_rev_max / regime_rev_exhaust_mult
            rev_e_max = e_rev_max / regime_rev_exhaust_mult
            trend_k_min = k_trend_min * regime_trend_exhaust_mult
            trend_e_min = e_trend_min * regime_trend_exhaust_mult
        else:
            rev_v_min = v_rev_min * regime_rev_range_mult
            rev_v_max = v_rev_max / regime_rev_range_mult
            rev_k_max = k_rev_max / regime_rev_range_mult
            rev_e_max = e_rev_max / regime_rev_range_mult
            trend_k_min = k_trend_min * regime_trend_range_mult
            trend_e_min = e_trend_min * regime_trend_range_mult

        side = int(sig_s[j])
        if side == 1:
            probe_short_v.append(v_ratio)
            probe_short_k.append(k_ratio)
            probe_short_e.append(e_ratio)
            recheck_active = bool(recheck_enabled and (i - last_recheck_arm_short_i) <= recheck_window_bars)
            wall_hit = directional_high and (
                (v_ratio >= rev_v_min and k_ratio <= rev_k_max and e_ratio <= rev_e_max)
                or (v_ratio <= rev_v_max and k_ratio <= rev_k_max and e_ratio <= rev_e_max)
                or (upper_wall_hit and v_ratio >= rev_v_min * 0.8 and e_ratio <= max(rev_e_max * 1.25, 1.0))
            )
            exhaustion_wall = directional_high and bool(
                decay_ratio <= decay_ratio_max
                and (upper_wall_hit or stalled_high)
                and v_ratio >= rev_v_min * 0.8
                and k_ratio <= rev_k_max * 1.1
                and e_ratio <= max(rev_e_max * 1.5, 1.1)
            )
            trend_push = directional_high and ((k_ratio >= trend_k_min and e_ratio >= trend_e_min) or (surge_active and is_up_bar))
            vacuum = vacuum_enabled and directional_high and v_ratio <= v_vac_max and k_ratio >= k_vac_min and e_ratio >= e_vac_min
            if wall_hit:
                keep_r.append(i)
                keep_s.append(side)
                stats["wall_hit_keep"] += 1
                stats["short_wall_hit_keep"] += 1
                if recheck_active:
                    stats["recheck_keep"] += 1
                    stats["short_recheck_keep"] += 1
                continue
            if trend_push:
                if exhaustion_high:
                    last_recheck_arm_short_i = i
                    stats["recheck_arm"] += 1
                    stats["short_recheck_arm"] += 1
                else:
                    stats["trend_push_block"] += 1
                    stats["short_trend_push_block"] += 1
                continue
            if recheck_active and not (wall_hit or exhaustion_wall):
                stats["recheck_block"] += 1
                stats["short_recheck_block"] += 1
                continue
            if vacuum:
                stats["vacuum_wait_block"] += 1
                stats["short_vacuum_wait_block"] += 1
                continue
            if fallback_keep_enabled:
                keep_r.append(i)
                keep_s.append(side)
                stats["fallback_keep"] += 1
                stats["short_fallback_keep"] += 1
            else:
                stats["fallback_drop"] += 1
                stats["short_fallback_drop"] += 1
        else:
            probe_long_v.append(v_ratio)
            probe_long_k.append(k_ratio)
            probe_long_e.append(e_ratio)
            recheck_active = bool(recheck_enabled and (i - last_recheck_arm_long_i) <= recheck_window_bars)
            wall_hit = directional_low and (
                (v_ratio >= rev_v_min and k_ratio <= rev_k_max and e_ratio <= rev_e_max)
                or (v_ratio <= rev_v_max and k_ratio <= rev_k_max and e_ratio <= rev_e_max)
                or (lower_wall_hit and v_ratio >= rev_v_min * 0.8 and e_ratio <= max(rev_e_max * 1.25, 1.0))
            )
            exhaustion_wall = directional_low and bool(
                decay_ratio <= decay_ratio_max
                and (lower_wall_hit or stalled_low)
                and v_ratio >= rev_v_min * 0.8
                and k_ratio <= rev_k_max * 1.1
                and e_ratio <= max(rev_e_max * 1.5, 1.1)
            )
            trend_push = directional_low and ((k_ratio >= trend_k_min and e_ratio >= trend_e_min) or (surge_active and is_down_bar))
            vacuum = vacuum_enabled and directional_low and v_ratio <= v_vac_max and k_ratio >= k_vac_min and e_ratio >= e_vac_min
            if wall_hit:
                keep_r.append(i)
                keep_s.append(side)
                stats["wall_hit_keep"] += 1
                stats["long_wall_hit_keep"] += 1
                if recheck_active:
                    stats["recheck_keep"] += 1
                    stats["long_recheck_keep"] += 1
                continue
            if trend_push:
                if exhaustion_low:
                    last_recheck_arm_long_i = i
                    stats["recheck_arm"] += 1
                    stats["long_recheck_arm"] += 1
                else:
                    stats["trend_push_block"] += 1
                    stats["long_trend_push_block"] += 1
                continue
            if recheck_active and not (wall_hit or exhaustion_wall):
                stats["recheck_block"] += 1
                stats["long_recheck_block"] += 1
                continue
            if vacuum:
                stats["vacuum_wait_block"] += 1
                stats["long_vacuum_wait_block"] += 1
                continue
            if fallback_keep_enabled:
                keep_r.append(i)
                keep_s.append(side)
                stats["fallback_keep"] += 1
                stats["long_fallback_keep"] += 1
            else:
                stats["fallback_drop"] += 1
                stats["long_fallback_drop"] += 1

    stats["kept_signals"] = int(len(keep_r))
    stats["exhaustion_rearm_keep"] = int(stats.get("recheck_keep", 0))
    stats["short_exhaustion_rearm_keep"] = int(stats.get("short_recheck_keep", 0))
    stats["long_exhaustion_rearm_keep"] = int(stats.get("long_recheck_keep", 0))
    stats["probe"] = {
        "all": {"v": _quantiles(probe_all_v), "k": _quantiles(probe_all_k), "e": _quantiles(probe_all_e)},
        "short": {"v": _quantiles(probe_short_v), "k": _quantiles(probe_short_k), "e": _quantiles(probe_short_e)},
        "long": {"v": _quantiles(probe_long_v), "k": _quantiles(probe_long_k), "e": _quantiles(probe_long_e)},
        "range": {"v": _quantiles(probe_range_v), "k": _quantiles(probe_range_k), "e": _quantiles(probe_range_e)},
        "trend": {"v": _quantiles(probe_trend_v), "k": _quantiles(probe_trend_k), "e": _quantiles(probe_trend_e)},
        "exhaust": {"v": _quantiles(probe_exhaust_v), "k": _quantiles(probe_exhaust_k), "e": _quantiles(probe_exhaust_e)},
    }
    return np.asarray(keep_r, dtype=np.int64), np.asarray(keep_s, dtype=np.int64), stats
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

    # RVR 事件: entity > 4x 均值
    is_event = np.zeros(n, dtype=np.bool_)
    for i in range(n):
        if not np.isnan(ent_mean[i]) and ent_mean[i] > 0:
            is_event[i] = entity[i] > ent_mean[i] * 4.0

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

    # ADX, PDI, MDI 计算 (周期14, Wilder's Smoothing)
    # 使用绝对价格计算，然后转换为百分比
    period = 14
    pdi = np.full(n, np.nan)
    mdi = np.full(n, np.nan)
    dx = np.full(n, np.nan)
    adx = np.full(n, np.nan)

    tr = np.zeros(n)
    plus_dm = np.zeros(n)
    minus_dm = np.zeros(n)

    for i in range(1, n):
        high_diff = h[i] - h[i - 1]
        low_diff = lo[i - 1] - lo[i]
        
        tr[i] = max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1]))
        
        if high_diff > low_diff and high_diff > 0:
            plus_dm[i] = high_diff
        if low_diff > high_diff and low_diff > 0:
            minus_dm[i] = low_diff

    # Wilder's smoothing with correct initialization
    ema_tr = np.zeros(n)
    ema_plus = np.zeros(n)
    ema_minus = np.zeros(n)

    multiplier = 1.0 / period
    
    # Start from index period (first valid index)
    for i in range(period, n):
        if i == period:
            ema_tr[i] = np.mean(tr[i - period + 1 : i + 1])
            ema_plus[i] = np.mean(plus_dm[i - period + 1 : i + 1])
            ema_minus[i] = np.mean(minus_dm[i - period + 1 : i + 1])
        else:
            ema_tr[i] = ema_tr[i - 1] * (1 - multiplier) + tr[i] * multiplier
            ema_plus[i] = ema_plus[i - 1] * (1 - multiplier) + plus_dm[i] * multiplier
            ema_minus[i] = ema_minus[i - 1] * (1 - multiplier) + minus_dm[i] * multiplier
        
        if ema_tr[i] > 0:
            pdi[i] = (ema_plus[i] / ema_tr[i]) * 100
            mdi[i] = (ema_minus[i] / ema_tr[i]) * 100
            
            di_diff = abs(pdi[i] - mdi[i])
            di_sum = pdi[i] + mdi[i]
            if di_sum > 0:
                dx[i] = (di_diff / di_sum) * 100
                
                if i == period:
                    adx[i] = dx[i]
                else:
                    adx[i] = adx[i - 1] * (1 - multiplier) + dx[i] * multiplier

    ema50 = np.full(n, np.nan)
    ema200 = np.full(n, np.nan)
    ema200_slope_pct = np.full(n, np.nan)
    if n > 0:
        p50 = 50
        p200 = 200
        a50 = 2.0 / (p50 + 1.0)
        a200 = 2.0 / (p200 + 1.0)
        for i in range(n):
            px = c[i]
            if px <= 0:
                continue
            if i == p200 - 1:
                ema200[i] = np.mean(c[:p200])
            elif i > p200 - 1 and not np.isnan(ema200[i - 1]):
                prev = ema200[i - 1]
                ema200[i] = a200 * px + (1.0 - a200) * prev
                if prev > 0:
                    ema200_slope_pct[i] = (ema200[i] - prev) / prev
            if i == p50 - 1:
                ema50[i] = np.mean(c[:p50])
            elif i > p50 - 1 and not np.isnan(ema50[i - 1]):
                ema50[i] = a50 * px + (1.0 - a50) * ema50[i - 1]

    regime_slope_thr = float(os.environ.get("VPE_REGIME_TREND_SLOPE_PCT", "0.0002") or 0.0002)
    regime_exhaust_lookback = int(float(os.environ.get("VPE_REGIME_EXHAUST_LOOKBACK", "6") or 6))
    regime_exhaust_decay = float(os.environ.get("VPE_REGIME_EXHAUST_DECAY_RATIO", "0.72") or 0.72)
    turnover = v * c
    turn_cs20 = np.cumsum(turnover)
    rr20 = np.zeros(n, dtype=np.float64)
    for i in range(n):
        if i >= 20:
            base_sum = turn_cs20[i - 1] - (turn_cs20[i - 21] if i - 21 >= 0 else 0.0)
            base_mean = base_sum / 20.0
            rr20[i] = (turnover[i] / base_mean) if base_mean > 0 else 0.0

    regime_state = np.zeros(n, dtype=np.int8)
    for i in range(n):
        if np.isnan(ema50[i]) or np.isnan(ema200[i]) or np.isnan(ema200_slope_pct[i]):
            continue
        bull_trend = c[i] > ema50[i] > ema200[i] and ema200_slope_pct[i] >= regime_slope_thr
        bear_trend = c[i] < ema50[i] < ema200[i] and ema200_slope_pct[i] <= -regime_slope_thr
        if not (bull_trend or bear_trend):
            regime_state[i] = 0
            continue
        peak_start = max(0, i - regime_exhaust_lookback)
        prev_peak = float(np.max(rr20[peak_start:i])) if i > peak_start else 0.0
        decay_ratio = (rr20[i] / prev_peak) if prev_peak > 0 else 1.0
        regime_state[i] = 2 if decay_ratio <= regime_exhaust_decay else 1

    atr = compute_atr_series(h, lo, c, 60)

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
        "adx": adx,
        "pdi": pdi,
        "mdi": mdi,
        "ema50": ema50,
        "ema200": ema200,
        "ema200_slope_pct": ema200_slope_pct,
        "regime_state": regime_state,
        "atr": atr,
        "n": n,
    }


def compute_atr_series(h, lo, c, period):
    n = len(h)
    tr = np.empty(n)
    tr[0] = h[0] - lo[0]
    for i in range(1, n):
        tr[i] = max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1]))
    atr = np.full(n, np.nan)
    cs = np.cumsum(tr)
    for i in range(period - 1, n):
        atr[i] = (cs[i] - (cs[i - period] if i >= period else 0.0)) / period
    return atr


def btc_master_series(btc_ind, ready_bars=200):
    ema50 = btc_ind["ema50"]
    ema200 = btc_ind["ema200"]
    n = len(ema50)
    master = np.zeros(n, dtype=np.int8)
    ready = np.zeros(n, dtype=np.bool_)
    for i in range(n):
        e50 = ema50[i]
        e200 = ema200[i]
        if not np.isnan(e50) and not np.isnan(e200) and e50 > 0 and e200 > 0 and i >= ready_bars:
            ready[i] = True
            if e50 > e200:
                master[i] = 1
            elif e50 < e200:
                master[i] = -1
            else:
                master[i] = 0
        else:
            master[i] = 0
            ready[i] = False
    return master, ready


def rolling_count(cond, window):
    n = len(cond)
    out = np.zeros(n, dtype=np.int64)
    s = 0
    for i in range(n):
        if cond[i]:
            s += 1
        if i >= window and cond[i - window]:
            s -= 1
        out[i] = s
    return out


def regime_switch(
    ind,
    btc_master,
    btc_ready,
    atr,
    adx_enter,
    adx_exit,
    touch_eps,
    touch_m,
    touch_k,
    bias_enter,
    bias_exit,
    slope_thr,
):
    n = ind["n"]
    c = ind["c"]
    hm = ind["h_max_4h"]
    lm = ind["l_min_4h"]
    adx = ind["adx"]
    ema50 = ind["ema50"]
    ema200 = ind["ema200"]
    slope = ind["ema200_slope_pct"]
    regime = np.zeros(n, dtype=np.int8)

    touch_u = np.zeros(n, dtype=np.bool_)
    touch_l = np.zeros(n, dtype=np.bool_)
    for i in range(n):
        if np.isnan(atr[i]) or atr[i] <= 0:
            continue
        if not np.isnan(hm[i]) and hm[i] > 0:
            touch_u[i] = ((hm[i] - c[i]) / atr[i]) <= touch_eps
        if not np.isnan(lm[i]) and lm[i] > 0:
            touch_l[i] = ((c[i] - lm[i]) / atr[i]) <= touch_eps

    touch_u_cnt = rolling_count(touch_u, touch_m)
    touch_l_cnt = rolling_count(touch_l, touch_m)

    state = np.int8(0)
    for i in range(n):
        mdir = btc_master[i]
        if not btc_ready[i] or mdir == 0:
            state = np.int8(0)
            regime[i] = state
            continue

        ax = adx[i]
        e50 = ema50[i]
        e200 = ema200[i]
        slp = slope[i]
        if np.isnan(ax) or np.isnan(e50) or np.isnan(e200) or np.isnan(slp) or e50 <= 0 or e200 <= 0:
            state = np.int8(0)
            regime[i] = state
            continue

        bias = abs((c[i] - e200) / e200) if e200 > 0 else 0.0

        if state == 0:
            if ax < adx_enter:
                regime[i] = state
                continue
            if bias_enter > 0 and bias < bias_enter:
                regime[i] = state
                continue
            if mdir > 0:
                if not (e50 > e200 and slp > slope_thr and touch_u_cnt[i] >= touch_k):
                    regime[i] = state
                    continue
                state = np.int8(1)
                regime[i] = state
                continue
            if mdir < 0:
                if not (e50 < e200 and slp < -slope_thr and touch_l_cnt[i] >= touch_k):
                    regime[i] = state
                    continue
                state = np.int8(-1)
                regime[i] = state
                continue
            regime[i] = state
            continue

        if ax <= adx_exit:
            state = np.int8(0)
            regime[i] = state
            continue
        if bias_exit > 0 and bias <= bias_exit:
            state = np.int8(0)
            regime[i] = state
            continue
        if state == 1 and not (mdir > 0 and e50 > e200 and slp > slope_thr):
            state = np.int8(0)
            regime[i] = state
            continue
        if state == -1 and not (mdir < 0 and e50 < e200 and slp < -slope_thr):
            state = np.int8(0)
            regime[i] = state
            continue

        regime[i] = state

    return regime


def gen_trend_signals(
    ind,
    regime,
    btc_master,
    btc_ready,
    entry_mode,
    break_bps,
    confirm_bps,
    retest_window,
    retest_bps,
    reclaim_bps,
    vol_min,
    vol_max,
    min_gap_bars=0,
    require_di=1,
    single_per_regime=1,
    bar_pos_min=0.0,
):
    n = ind["n"]
    c = ind["c"]
    h = ind["h"]
    lo = ind["lo"]
    hm = ind["h_max_4h"]
    lm = ind["l_min_4h"]
    vr = ind["vol_ratio"]
    is_event = ind["is_event"]
    pdi = ind["pdi"]
    mdi = ind["mdi"]

    rows = np.empty(n, dtype=np.int64)
    entry = np.empty(n, dtype=np.int64)
    sides = np.empty(n, dtype=np.int64)
    cnt = 0

    last_entry_bar = -10_000_000
    active_regime = np.int8(0)
    used_in_regime = False

    mode = str(entry_mode or "confirm").lower()
    if mode == "confirm":
        for i in range(n - 1):
            rg_i = regime[i]
            if rg_i != active_regime:
                active_regime = np.int8(rg_i)
                used_in_regime = False
            if single_per_regime and active_regime != 0 and used_in_regime:
                continue
            if i + 1 <= last_entry_bar + int(min_gap_bars):
                continue
            if not btc_ready[i]:
                continue
            mdir = btc_master[i]
            if mdir == 0:
                continue
            if is_event[i]:
                continue
            vri = vr[i]
            if np.isnan(vri) or vri < vol_min or vri > vol_max:
                continue
            if rg_i == 1 and mdir > 0:
                if require_di:
                    pd = pdi[i]
                    md = mdi[i]
                    if np.isnan(pd) or np.isnan(md) or not (pd > md):
                        continue
                hmi = hm[i]
                if np.isnan(hmi) or hmi <= 0:
                    continue
                if c[i] <= hmi * (1.0 + break_bps):
                    continue
                if lo[i] < hmi * (1.0 - confirm_bps):
                    continue
                if bar_pos_min > 0:
                    rg0 = h[i] - lo[i]
                    if rg0 > 1e-12:
                        pos0 = (c[i] - lo[i]) / rg0
                        if pos0 < bar_pos_min:
                            continue
                rows[cnt] = i
                entry[cnt] = i + 1
                sides[cnt] = 0
                cnt += 1
                last_entry_bar = i + 1
                used_in_regime = True
            elif rg_i == -1 and mdir < 0:
                if require_di:
                    pd = pdi[i]
                    md = mdi[i]
                    if np.isnan(pd) or np.isnan(md) or not (md > pd):
                        continue
                lmi = lm[i]
                if np.isnan(lmi) or lmi <= 0:
                    continue
                if c[i] >= lmi * (1.0 - break_bps):
                    continue
                if h[i] > lmi * (1.0 + confirm_bps):
                    continue
                if bar_pos_min > 0:
                    rg0 = h[i] - lo[i]
                    if rg0 > 1e-12:
                        pos0 = (h[i] - c[i]) / rg0
                        if pos0 < bar_pos_min:
                            continue
                rows[cnt] = i
                entry[cnt] = i + 1
                sides[cnt] = 1
                cnt += 1
                last_entry_bar = i + 1
                used_in_regime = True

        return rows[:cnt], entry[:cnt], sides[:cnt]

    if mode == "pullback":
        for i in range(n - 1):
            rg_i = regime[i]
            if rg_i != active_regime:
                active_regime = np.int8(rg_i)
                used_in_regime = False
            if single_per_regime and active_regime != 0 and used_in_regime:
                continue
            if i + 1 <= last_entry_bar + int(min_gap_bars):
                continue
            if not btc_ready[i]:
                continue
            mdir = btc_master[i]
            if mdir == 0:
                continue
            if is_event[i]:
                continue
            vri = vr[i]
            if np.isnan(vri) or vri < vol_min or vri > vol_max:
                continue
            if rg_i == 1 and mdir > 0:
                if require_di:
                    pd = pdi[i]
                    md = mdi[i]
                    if np.isnan(pd) or np.isnan(md) or not (pd > md):
                        continue
                hmi = hm[i]
                if np.isnan(hmi) or hmi <= 0:
                    continue
                if c[i] < hmi * (1.0 + confirm_bps):
                    continue
                if lo[i] > hmi * (1.0 + retest_bps):
                    continue
                if c[i] < hmi * (1.0 + reclaim_bps):
                    continue
                if bar_pos_min > 0:
                    rg0 = h[i] - lo[i]
                    if rg0 > 1e-12:
                        pos0 = (c[i] - lo[i]) / rg0
                        if pos0 < bar_pos_min:
                            continue
                rows[cnt] = i
                entry[cnt] = i + 1
                sides[cnt] = 0
                cnt += 1
                last_entry_bar = i + 1
                used_in_regime = True
            elif rg_i == -1 and mdir < 0:
                if require_di:
                    pd = pdi[i]
                    md = mdi[i]
                    if np.isnan(pd) or np.isnan(md) or not (md > pd):
                        continue
                lmi = lm[i]
                if np.isnan(lmi) or lmi <= 0:
                    continue
                if c[i] > lmi * (1.0 - confirm_bps):
                    continue
                if h[i] < lmi * (1.0 - retest_bps):
                    continue
                if c[i] > lmi * (1.0 - reclaim_bps):
                    continue
                if bar_pos_min > 0:
                    rg0 = h[i] - lo[i]
                    if rg0 > 1e-12:
                        pos0 = (h[i] - c[i]) / rg0
                        if pos0 < bar_pos_min:
                            continue
                rows[cnt] = i
                entry[cnt] = i + 1
                sides[cnt] = 1
                cnt += 1
                last_entry_bar = i + 1
                used_in_regime = True

        return rows[:cnt], entry[:cnt], sides[:cnt]

    pending_side = np.int8(0)
    pending_level = 0.0
    pending_expire = -1

    for i in range(n - 1):
        rg_i = regime[i]
        if rg_i != active_regime:
            active_regime = np.int8(rg_i)
            used_in_regime = False
            pending_side = np.int8(0)
            pending_level = 0.0
            pending_expire = -1
        if single_per_regime and active_regime != 0 and used_in_regime:
            continue
        if i + 1 <= last_entry_bar + int(min_gap_bars):
            continue
        if not btc_ready[i]:
            pending_side = np.int8(0)
            pending_level = 0.0
            pending_expire = -1
            continue
        mdir = btc_master[i]
        if mdir == 0:
            pending_side = np.int8(0)
            pending_level = 0.0
            pending_expire = -1
            continue
        if is_event[i]:
            continue
        vri = vr[i]
        if np.isnan(vri) or vri < vol_min or vri > vol_max:
            continue

        if pending_side != 0 and i > pending_expire:
            pending_side = np.int8(0)
            pending_level = 0.0
            pending_expire = -1

        if pending_side == 0:
            if rg_i == 1 and mdir > 0:
                if require_di:
                    pd = pdi[i]
                    md = mdi[i]
                    if np.isnan(pd) or np.isnan(md) or not (pd > md):
                        continue
                hmi = hm[i]
                if np.isnan(hmi) or hmi <= 0:
                    continue
                if c[i] <= hmi * (1.0 + break_bps):
                    continue
                pending_side = np.int8(1)
                pending_level = float(hmi)
                pending_expire = i + max(1, int(retest_window))
            elif rg_i == -1 and mdir < 0:
                if require_di:
                    pd = pdi[i]
                    md = mdi[i]
                    if np.isnan(pd) or np.isnan(md) or not (md > pd):
                        continue
                lmi = lm[i]
                if np.isnan(lmi) or lmi <= 0:
                    continue
                if c[i] >= lmi * (1.0 - break_bps):
                    continue
                pending_side = np.int8(-1)
                pending_level = float(lmi)
                pending_expire = i + max(1, int(retest_window))
            continue

        if pending_side == 1:
            if rg_i != 1 or mdir <= 0:
                pending_side = np.int8(0)
                pending_level = 0.0
                pending_expire = -1
                continue
            if lo[i] <= pending_level * (1.0 + retest_bps) and c[i] >= pending_level * (1.0 + reclaim_bps):
                if bar_pos_min > 0:
                    rg0 = h[i] - lo[i]
                    if rg0 > 1e-12:
                        pos0 = (c[i] - lo[i]) / rg0
                        if pos0 < bar_pos_min:
                            continue
                rows[cnt] = i
                entry[cnt] = i + 1
                sides[cnt] = 0
                cnt += 1
                last_entry_bar = i + 1
                used_in_regime = True
                pending_side = np.int8(0)
                pending_level = 0.0
                pending_expire = -1
        elif pending_side == -1:
            if rg_i != -1 or mdir >= 0:
                pending_side = np.int8(0)
                pending_level = 0.0
                pending_expire = -1
                continue
            if h[i] >= pending_level * (1.0 - retest_bps) and c[i] <= pending_level * (1.0 - reclaim_bps):
                if bar_pos_min > 0:
                    rg0 = h[i] - lo[i]
                    if rg0 > 1e-12:
                        pos0 = (h[i] - c[i]) / rg0
                        if pos0 < bar_pos_min:
                            continue
                rows[cnt] = i
                entry[cnt] = i + 1
                sides[cnt] = 1
                cnt += 1
                last_entry_bar = i + 1
                used_in_regime = True
                pending_side = np.int8(0)
                pending_level = 0.0
                pending_expire = -1

    return rows[:cnt], entry[:cnt], sides[:cnt]


def merge_signals(rev_r, rev_s, rev_entry, tr_r, tr_s, tr_entry):
    n0 = len(rev_r)
    n1 = len(tr_r)
    rows = np.empty(n0 + n1, dtype=np.int64)
    entry = np.empty(n0 + n1, dtype=np.int64)
    sides = np.empty(n0 + n1, dtype=np.int64)
    stype = np.empty(n0 + n1, dtype=np.int8)
    if n0 > 0:
        rows[:n0] = rev_r
        entry[:n0] = rev_entry
        sides[:n0] = rev_s
        stype[:n0] = 0
    if n1 > 0:
        rows[n0:] = tr_r
        entry[n0:] = tr_entry
        sides[n0:] = tr_s
        stype[n0:] = 1
    order = np.lexsort((stype, entry))
    return rows[order], entry[order], sides[order], stype[order]


def apply_signal_gates(
    rows,
    entry,
    sides,
    stype,
    regime,
    btc_master,
    allow_reversal_in_trend_same_dir=True,
    strict_reversal_block_in_trend=False,
):
    n = len(rows)
    out_r = np.empty(n, dtype=np.int64)
    out_e = np.empty(n, dtype=np.int64)
    out_s = np.empty(n, dtype=np.int64)
    out_t = np.empty(n, dtype=np.int8)
    cnt = 0
    for i in range(n):
        sb = rows[i]
        eb = entry[i]
        sd = sides[i]
        tp = stype[i]
        if sb < 0:
            continue
        mdir = btc_master[sb]
        if mdir > 0 and sd == 1:
            continue
        if mdir < 0 and sd == 0:
            continue
        rg = regime[sb]
        if rg == 1:
            if tp == 0 and sd == 1:
                continue
            if tp == 0 and strict_reversal_block_in_trend:
                continue
            if tp == 0 and sd == 0 and not allow_reversal_in_trend_same_dir:
                continue
        elif rg == -1:
            if tp == 0 and sd == 0:
                continue
            if tp == 0 and strict_reversal_block_in_trend:
                continue
            if tp == 0 and sd == 1 and not allow_reversal_in_trend_same_dir:
                continue
        out_r[cnt] = sb
        out_e[cnt] = eb
        out_s[cnt] = sd
        out_t[cnt] = tp
        cnt += 1
    return out_r[:cnt], out_e[:cnt], out_s[:cnt], out_t[:cnt]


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


def calc_metrics_compound(prs, years, risk_pct=0.05):
    nt = len(prs)
    if nt == 0:
        return None

    total_R = float(np.sum(prs))
    avg_R = float(np.mean(prs))
    wins = int(np.sum(prs > 0))
    wr = wins / nt

    gw = float(np.sum(prs[prs > 0]))
    gl = float(np.abs(np.sum(prs[prs < 0])))
    pf = gw / gl if gl > 1e-12 else 999.0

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

    equity = np.empty(nt + 1, dtype=np.float64)
    equity[0] = 1.0
    for i in range(nt):
        equity[i + 1] = equity[i] * (1.0 + float(prs[i]) * float(risk_pct))
        if equity[i + 1] <= 1e-12:
            equity[i + 1] = 1e-12

    peak = np.maximum.accumulate(equity)
    dd = 1.0 - (equity / peak)
    max_dd = float(np.max(dd))

    final_equity = float(equity[-1])
    cagr = (final_equity ** (1.0 / years) - 1.0) if years > 1e-12 else 0.0

    cagr_pct = cagr * 100
    max_dd_pct = max_dd * 100
    ret_dd = cagr_pct / max_dd_pct if max_dd_pct > 1e-12 else 0.0

    return {
        "n_trades": nt,
        "n_yr": round(n_yr, 1),
        "total_R": round(total_R, 2),
        "avg_R": round(avg_R, 4),
        "wr": round(wr, 4),
        "pf": round(pf, 2),
        "max_cl": max_cl,
        "cagr_pct": round(cagr_pct, 1),
        "max_dd_pct": round(max_dd_pct, 1),
        "ret_dd": round(ret_dd, 1),
        "final_equity": round(final_equity, 4),
    }
