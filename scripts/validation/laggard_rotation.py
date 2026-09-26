#!/usr/bin/env python3
"""
② Laggard Rotation 验证
========================
验证核心问题:
  > 在 BTC 强趋势段中, 按相对强弱(RS)把 alt 分成 Leader/Mid/Laggard,
    MR 策略在这三组上的表现是否有显著差异?
  > 若 Laggard 组的 MR 表现优于 Leader 组, 说明"强趋势中选滞涨币"是有效的,
    系统改进方向 = 趋势段仓位倾斜到 Laggard 组.

设计:
  1. RS 定义: 趋势段内 alt 累计收益 / BTC 累计收益
     - RS > 1 = 跑赢大盘 (Leader)
     - RS < 1 = 跑输大盘 (Laggard)
  2. RS 计算窗口: 整个趋势段 (段首到段末). 这是"理论最优"口径——
     事后知道整段谁涨得多/少. 实战可行口径(滚动RS)留作后续.
  3. 分组: 在每个趋势段内, 按 RS 排名分 Leader(前1/3)/Mid/Laggard(后1/3)
  4. MR 表现: 复用 bt4 全量交易, 按交易入场时所在段的组归属分桶
  5. 对比: Leader vs Mid vs Laggard 的 WR/avg_R/total_R/DD

输出:
  outputs/laggard_rotation_20260806/
    rs_ranking.json          (每段的RS排名)
    group_comparison.json    (三组MR表现对比)
    summary.md               (可读结论)

用法:
  python scripts/validation/laggard_rotation.py
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path
from statistics import mean

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.coin_registry import COIN_MAP, STRATEGIES_DIR, DATA_DIR
from engine.backtest import precompute, gen_signals, bt_v4
from scripts.validation.regime_labels import load_regime_labels

OUT_DIR = ROOT / "outputs" / "laggard_rotation_20260806"
OUT_DIR.mkdir(parents=True, exist_ok=True)

# 趋势段最小持续 bar 数 (4H级, 即 3m 级 80*k)
# 只对持续足够长的段做 RS 排名, 短段噪声大
MIN_SEGMENT_4H_BARS = 6  # 6*4h = 24h, 至少一天的趋势段


def _ema(x, period):
    a = 2.0 / (period + 1.0)
    e = np.full(len(x), np.nan)
    if len(x) < period:
        return e
    e[period - 1] = np.mean(x[:period])
    for i in range(period, len(x)):
        e[i] = a * x[i] + (1 - a) * e[i - 1]
    return e


def _resample_3m_to_4h(df_3m):
    n = df_3m.height
    n4 = n // 80
    if n4 == 0:
        return None
    trim = n4 * 80
    ts = df_3m["timestamp"].to_numpy()[:trim].reshape(n4, 80)[:, 0]
    c = df_3m["close"].to_numpy()[:trim].reshape(n4, 80)[:, -1]
    return ts, c


def identify_trend_segments(btc_2y_path: Path) -> list[dict]:
    """识别 BTC 4H 的 STRONG_BULL / STRONG_BEAR / BULL / BEAR 连续段.

    返回每段: {regime, start_ts, end_ts, start_4h_idx, end_4h_idx, bars_4h}
    """
    df = pl.read_parquet(btc_2y_path).sort("timestamp")
    ts4, c4 = _resample_3m_to_4h(df)
    e50 = _ema(c4, 50)
    e200 = _ema(c4, 200)
    valid = ~(np.isnan(e50) | np.isnan(e200))
    bias = (c4 - e200) / e200

    label = np.full(len(c4), "NEUTRAL", dtype=object)
    v = valid
    label_v = label[v]
    bias_v = bias[v]
    up = e50[v] > e200[v]
    label_v[(up) & (bias_v > 0.08)] = "STRONG_BULL"
    label_v[(~up) & (bias_v < -0.08)] = "STRONG_BEAR"
    rest = label_v == "NEUTRAL"
    label_v[rest & (up) & (bias_v > 0.01)] = "BULL"
    label_v[rest & (~up) & (bias_v < -0.01)] = "BEAR"
    label[v] = label_v

    # 提取连续段
    segments = []
    cur = None
    start_i = None
    for i in range(len(label)):
        if label[i] != cur:
            if cur is not None and cur != "NEUTRAL":
                segments.append((cur, start_i, i - 1))
            cur = label[i]
            start_i = i
    if cur is not None and cur != "NEUTRAL":
        segments.append((cur, start_i, len(label) - 1))

    out = []
    for regime, s, e in segments:
        bars_4h = e - s + 1
        if bars_4h < MIN_SEGMENT_4H_BARS:
            continue
        out.append({
            "regime": regime,
            "start_ts": int(ts4[s]),
            "end_ts": int(ts4[e]),
            "start_4h_idx": int(s),
            "end_4h_idx": int(e),
            "bars_4h": int(bars_4h),
        })
    return out


def compute_segment_rs(segment: dict, btc_ret: float, alt_data: dict[str, pl.DataFrame]) -> dict[str, float]:
    """计算单个趋势段内每个 alt 的 RS = alt收益 / BTC收益.

    alt收益 = 该段内 alt 的 (end_close / start_close - 1)
    BTC收益 由参数传入 (避免重复计算)
    """
    s_ts = segment["start_ts"]
    e_ts = segment["end_ts"]
    rs = {}
    for coin, df in alt_data.items():
        ts = df["timestamp"].to_numpy()
        close = df["close"].to_numpy()
        # 找段首段尾对应的 bar
        i_s = int(np.searchsorted(ts, s_ts, side="left"))
        i_e = int(np.searchsorted(ts, e_ts, side="right") - 1)
        if i_s >= len(ts) or i_e < 0 or i_e <= i_s:
            continue
        p_s = close[i_s]
        p_e = close[i_e]
        if p_s <= 0:
            continue
        alt_ret = p_e / p_s - 1.0
        if abs(btc_ret) < 1e-9:
            continue
        rs[coin] = alt_ret / btc_ret
    return rs


def rank_into_groups(rs: dict[str, float], regime: str) -> dict[str, str]:
    """按 RS 排名分 Leader/Mid/Laggard.

    强多(BULL/STRONG_BULL): RS高=Leader(涨得多), RS低=Laggard(滞涨)
    强空(BEAR/STRONG_BEAR): RS低=Leader(跌得少=抗跌强), RS高=Laggard(跌得多)
      注意: 下跌段 RS = alt_ret/btc_ret, alt_ret 为负.
      RS > 1 表示 alt 跌得比 BTC 更多 (更弱); RS < 1 表示跌得更少 (更强).
      所以下跌段 Leader = RS 低 (抗跌), Laggard = RS 高 (超跌/补跌候选).
    """
    if len(rs) < 3:
        return {c: "Mid" for c in rs}
    sorted_coins = sorted(rs.items(), key=lambda x: x[1])
    n = len(sorted_coins)
    third = max(1, n // 3)

    groups = {}
    is_down = "BEAR" in regime
    for i, (coin, r) in enumerate(sorted_coins):
        if is_down:
            # 下跌段: RS 低 = 抗跌 = Leader; RS 高 = 超跌 = Laggard(补跌候选)
            if i < third:
                groups[coin] = "Leader"      # 抗跌
            elif i >= n - third:
                groups[coin] = "Laggard"     # 超跌
            else:
                groups[coin] = "Mid"
        else:
            # 上涨段: RS 高 = 涨得多 = Leader; RS 低 = 滞涨 = Laggard
            if i < third:
                groups[coin] = "Laggard"     # 滞涨
            elif i >= n - third:
                groups[coin] = "Leader"      # 领涨
            else:
                groups[coin] = "Mid"
    return groups


def load_all_alt_data(coins: list[str]) -> dict[str, pl.DataFrame]:
    out = {}
    for coin in coins:
        p = DATA_DIR / f"{coin.lower()}_futures_3m_2y.parquet"
        if p.exists():
            try:
                out[coin] = pl.read_parquet(p).sort("timestamp")
            except Exception:
                pass
    return out


def run_bt4_for_coins(coins: list[str]) -> dict[str, list[dict]]:
    """对每个币跑 bt4, 返回 {coin: trades}."""
    all_trades = {}
    for coin in coins:
        try:
            cfg = json.loads((STRATEGIES_DIR / COIN_MAP[coin][0]).read_text(encoding="utf-8"))
            df = pl.read_parquet(DATA_DIR / f"{coin.lower()}_futures_3m_2y.parquet").sort("timestamp")
            ind = precompute(df)
            sig = cfg["signal"]
            ex = cfg["exit_rules"]
            cost = cfg["cost_model"]["total_per_side"]
            sig_r, sig_s = gen_signals(
                ind["omega"], ind["is_event"], ind["vol_ratio"],
                ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"],
                ind["c"], ind["adx"], ind["pdi"], ind["mdi"],
                float(sig["omega_range"][0]), float(sig["omega_range"][1]),
                float(sig["volume_ratio_max"]), float(sig["edge_threshold"]),
                bool(sig["kappa_direction_filter"]),
                bool(sig.get("adx_filter", False)), float(sig.get("adx_threshold", 25.0)),
            )
            if len(sig_r) == 0:
                all_trades[coin] = []
                continue
            pnl = bt_v4(
                ind["h"], ind["lo"], ind["c"], ind["o"], sig_r, sig_s,
                float(ex["atr_sl_multiplier"]), int(ex["atr_period"]),
                float(ex["trailing_step"]), float(ex["max_rr"]),
                int(ex["cooldown_bars"]), int(ex["confirm_bars"]),
                int(ex["max_hold_bars"]), float(cost),
            )
            # 重算 entry/exit bar (与 batch_regime_attribution 同逻辑)
            trades = _reconstruct_trades(ind, df, sig_r, sig_s, ex, cost, coin)
            all_trades[coin] = trades
            print(f"  [bt4] {coin}: {len(trades)} trades")
        except Exception as e:
            print(f"  [bt4] {coin}: ERROR {e}")
            all_trades[coin] = []
    return all_trades


def _reconstruct_trades(ind, df, sig_r, sig_s, ex, cost, coin):
    """复刻 bt4 的 entry/exit bar 逻辑, 返回带 ts 的交易."""
    H = ind["h"]; L = ind["lo"]; C = ind["c"]; O = ind["o"]
    ts = df["timestamp"].to_numpy()
    n = len(H)
    atr = ind.get("atr")
    if atr is None:
        from engine.backtest import compute_atr_series
        atr = compute_atr_series(H, L, C, int(ex["atr_period"]))
    cooldown = int(ex["cooldown_bars"])
    confirm = int(ex["confirm_bars"])
    max_hold = int(ex["max_hold_bars"])
    atr_sl = float(ex["atr_sl_multiplier"])
    trail_step = float(ex["trailing_step"])
    max_rr = float(ex["max_rr"])
    cost_per_side = float(cost)

    trades = []
    last_exit = -1
    for si in range(len(sig_r)):
        sb = int(sig_r[si])
        side = int(sig_s[si])
        eb = sb + confirm
        if eb >= n or eb <= last_exit + cooldown:
            continue
        if np.isnan(atr[sb]):
            continue
        sd = atr[sb] * atr_sl
        ep_raw = O[eb]
        if sd < 1e-12 or ep_raw < 1e-12:
            continue
        ep = ep_raw * (1.0 + cost_per_side) if side == 0 else ep_raw * (1.0 - cost_per_side)
        tsl = ep - sd if side == 0 else ep + sd
        best_r = 0.0
        xb = min(eb + max_hold, n) - 1
        exited = False
        pr = 0.0
        for k in range(eb, min(eb + max_hold, n)):
            if side == 0:
                if L[k] <= tsl:
                    pr = max(best_r - trail_step, 0.0) if best_r > 0 else -1.0
                    xb = k; exited = True; break
                cr = (H[k] - ep) / sd
            else:
                if H[k] >= tsl:
                    pr = max(best_r - trail_step, 0.0) if best_r > 0 else -1.0
                    xb = k; exited = True; break
                cr = (ep - L[k]) / sd
            if cr > best_r:
                best_r = cr
                if best_r >= trail_step:
                    tsl = (ep + (best_r - trail_step) * sd) if side == 0 else (ep - (best_r - trail_step) * sd)
            if best_r >= max_rr:
                pr = max_rr - trail_step
                xb = k; exited = True; break
        if not exited:
            pr = ((C[xb] - ep) / sd) if side == 0 else ((ep - C[xb]) / sd)
        pr -= ep * cost_per_side / sd
        last_exit = xb
        trades.append({
            "coin": coin,
            "side": "LONG" if side == 0 else "SHORT",
            "entry_ts": int(ts[eb]),
            "exit_ts": int(ts[xb]),
            "pnl_r": float(pr),
        })
    return trades


def assign_group_to_trades(
    trades_by_coin: dict[str, list[dict]],
    segments: list[dict],
    alt_data: dict[str, pl.DataFrame],
    btc_df: pl.DataFrame,
) -> tuple[list[dict], list[dict]]:
    """给每笔交易打上所在趋势段的 Leader/Mid/Laggard 组.

    返回 (tagged_trades, segment_rankings)
    """
    # 预计算 BTC 在每个段的收益
    btc_ts = btc_df["timestamp"].to_numpy()
    btc_close = btc_df["close"].to_numpy()

    segment_rankings = []
    # 为每个段预计算 group 映射
    seg_groups: dict[int, dict[str, str]] = {}

    for si, seg in enumerate(segments):
        i_s = int(np.searchsorted(btc_ts, seg["start_ts"], side="left"))
        i_e = int(np.searchsorted(btc_ts, seg["end_ts"], side="right") - 1)
        if i_s >= len(btc_ts) or i_e < 0 or i_e <= i_s:
            continue
        btc_ret = btc_close[i_e] / btc_close[i_s] - 1.0
        seg["btc_ret"] = float(btc_ret)
        rs = compute_segment_rs(seg, btc_ret, alt_data)
        groups = rank_into_groups(rs, seg["regime"])
        seg_groups[si] = groups
        segment_rankings.append({
            "seg_idx": si,
            "regime": seg["regime"],
            "start_ts": seg["start_ts"],
            "end_ts": seg["end_ts"],
            "bars_4h": seg["bars_4h"],
            "btc_ret": round(btc_ret, 4),
            "rs": {k: round(v, 3) for k, v in sorted(rs.items(), key=lambda x: x[1])},
            "groups": groups,
        })

    # 给交易打组
    tagged = []
    for coin, trades in trades_by_coin.items():
        for t in trades:
            ets = t["entry_ts"]
            # 找入场时刻所在的段
            group = "NO_TREND"  # 默认: 不在任何趋势段 (即 NEUTRAL 段)
            seg_regime = "NEUTRAL"
            for si, seg in enumerate(segments):
                if seg["start_ts"] <= ets <= seg["end_ts"]:
                    group = seg_groups.get(si, {}).get(coin, "Mid")
                    seg_regime = seg["regime"]
                    break
            t["group"] = group
            t["seg_regime"] = seg_regime
            tagged.append(t)

    return tagged, segment_rankings


def _stats(trades: list[dict]) -> dict:
    if not trades:
        return {"count": 0, "win_rate": 0.0, "total_pnl_r": 0.0, "avg_pnl_r": 0.0,
                "max_consec_loss": 0, "max_drawdown_r": 0.0}
    pnls = [float(t["pnl_r"]) for t in trades]
    wins = sum(1 for p in pnls if p > 0)
    n = len(pnls)
    max_cl = 0; cur_cl = 0
    for p in pnls:
        if p <= 0:
            cur_cl += 1; max_cl = max(max_cl, cur_cl)
        else:
            cur_cl = 0
    cum = np.cumsum(pnls)
    running_max = np.maximum.accumulate(cum)
    dd = cum - running_max
    max_dd = float(dd.min()) if len(dd) > 0 else 0.0
    return {
        "count": n,
        "win_rate": round(wins / n, 4),
        "total_pnl_r": round(sum(pnls), 4),
        "avg_pnl_r": round(mean(pnls), 4),
        "max_consec_loss": int(max_cl),
        "max_drawdown_r": round(max_dd, 4),
    }


def main():
    coins = sorted([c for c in COIN_MAP if (DATA_DIR / f"{c.lower()}_futures_3m_2y.parquet").exists()])
    print(f"待验证币种 ({len(coins)}): {coins}")

    btc_path = DATA_DIR / "btc_futures_3m_2y.parquet"
    print("\n=== 识别 BTC 趋势段 ===")
    segments = identify_trend_segments(btc_path)
    print(f"趋势段 (>= {MIN_SEGMENT_4H_BARS}*4h): {len(segments)} 段")
    by_regime = defaultdict(int)
    for s in segments:
        by_regime[s["regime"]] += 1
    for r, c in sorted(by_regime.items()):
        print(f"  {r}: {c} 段")

    print("\n=== 加载 alt 数据 ===")
    alt_data = load_all_alt_data(coins)
    btc_df = pl.read_parquet(btc_path).sort("timestamp")

    print("\n=== 跑 bt4 交易 (复用 batch 逻辑) ===")
    trades_by_coin = run_bt4_for_coins(coins)
    total_trades = sum(len(t) for t in trades_by_coin.values())
    print(f"总交易数: {total_trades}")

    print("\n=== 计算 RS 排名 + 给交易打组 ===")
    tagged, seg_rankings = assign_group_to_trades(trades_by_coin, segments, alt_data, btc_df)

    # 保存 RS 排名
    (OUT_DIR / "rs_ranking.json").write_text(
        json.dumps(seg_rankings, ensure_ascii=False, indent=2), encoding="utf-8")

    # 分组对比: 全部趋势段合并
    print("\n=== 分组对比 (全部趋势段合并) ===")
    by_group = defaultdict(list)
    for t in tagged:
        by_group[t["group"]].append(t)

    group_stats = {}
    for g in ["Leader", "Mid", "Laggard", "NO_TREND"]:
        group_stats[g] = _stats(by_group.get(g, []))

    # 按 regime × group 细分 (强多/强空分别看)
    by_rg = defaultdict(lambda: defaultdict(list))
    for t in tagged:
        by_rg[t["seg_regime"]][t["group"]].append(t)

    regime_group_stats = {}
    for regime in ["STRONG_BULL", "BULL", "BEAR", "STRONG_BEAR", "NEUTRAL"]:
        regime_group_stats[regime] = {}
        for g in ["Leader", "Mid", "Laggard", "NO_TREND"]:
            regime_group_stats[regime][g] = _stats(by_rg.get(regime, {}).get(g, []))

    result = {
        "total_trades": total_trades,
        "total_segments": len(segments),
        "by_group": group_stats,
        "by_regime_group": regime_group_stats,
    }
    (OUT_DIR / "group_comparison.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    # 写摘要
    _write_summary(result, seg_rankings, segments)
    print(f"\n[done] 输出到 {OUT_DIR}")


def _write_summary(result, seg_rankings, segments):
    lines = []
    lines.append("# ② Laggard Rotation 验证报告\n")
    lines.append(f"- 币种: 24  - 趋势段: {result['total_segments']}  - 总交易: {result['total_trades']}")
    lines.append(f"- RS 定义: 趋势段内 alt累计收益 / BTC累计收益")
    lines.append(f"- 分组: 每段内按RS排名, 前1/3=Leader, 后1/3=Laggard")
    lines.append(f"- 上涨段Laggard=滞涨(RS低); 下跌段Laggard=超跌(RS高, 补跌候选)\n")

    lines.append("## 全局分组对比 (核心结论)\n")
    lines.append("| group | n | WR | total_R | avg_R | max_CL | max_DD_R |")
    lines.append("|---|---|---|---|---|---|---|")
    for g in ["Leader", "Mid", "Laggard", "NO_TREND"]:
        s = result["by_group"].get(g, {})
        lines.append(f"| {g} | {s.get('count',0)} | {s.get('win_rate',0):.2%} | "
                     f"{s.get('total_pnl_r',0):.2f} | {s.get('avg_pnl_r',0):.4f} | "
                     f"{s.get('max_consec_loss',0)} | {s.get('max_drawdown_r',0):.2f} |")

    lines.append("\n## 按 regime × group 细分\n")
    for regime in ["STRONG_BULL", "BULL", "BEAR", "STRONG_BEAR"]:
        rg = result["by_regime_group"].get(regime, {})
        total = sum(rg.get(g, {}).get("count", 0) for g in ["Leader", "Mid", "Laggard"])
        if total == 0:
            continue
        lines.append(f"### {regime}\n")
        lines.append("| group | n | WR | avg_R | total_R |")
        lines.append("|---|---|---|---|---|")
        for g in ["Leader", "Mid", "Laggard"]:
            s = rg.get(g, {})
            lines.append(f"| {g} | {s.get('count',0)} | {s.get('win_rate',0):.2%} | "
                         f"{s.get('avg_pnl_r',0):.4f} | {s.get('total_pnl_r',0):.2f} |")
        lines.append("")

    # 自动判断
    lines.append("## 结论判读\n")
    ldr = result["by_group"].get("Leader", {})
    lag = result["by_group"].get("Laggard", {})
    ldr_avg = ldr.get("avg_pnl_r", 0)
    lag_avg = lag.get("avg_pnl_r", 0)
    diff = lag_avg - ldr_avg
    lines.append(f"- Leader avg_R: {ldr_avg:.4f}  vs  Laggard avg_R: {lag_avg:.4f}  (差: {diff:+.4f})")
    if diff > 0.01:
        lines.append(f"- **Laggard 组表现优于 Leader 组 (avg_R 高 {diff:.4f})** → 滞涨币假设成立, 仓位倾斜到Laggard有价值")
    elif diff < -0.01:
        lines.append(f"- **Laggard 组表现差于 Leader 组 (avg_R 低 {abs(diff):.4f})** → 滞涨币假设不成立, 强者恒强")
    else:
        lines.append(f"- **两组表现接近 (差 {abs(diff):.4f})** → 滞涨币假设不成立, RS排名对MR无区分度")

    (OUT_DIR / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"[summary] 已写入 {OUT_DIR / 'summary.md'}")


if __name__ == "__main__":
    main()
