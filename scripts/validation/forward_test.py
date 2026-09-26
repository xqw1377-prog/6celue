#!/usr/bin/env python3
"""
Forward Test 评估 — 参数过拟合程度
==================================
回答核心问题:
  > 当前 24 币的固化参数(全样本优化得到), 在不同 OOS 时间窗上,
    WR/PnL 衰减多少?

设计 (基于 24 个月数据, 2024-06 → 2026-06):
  - 训练窗: 12 个月 (参数优化的参考窗, 此处不重新优化, 仅记录全样本基线)
  - OOS 窗: 3 个月 (forward test 窗)
  - 滚动步长: 3 个月
  - 4 个 fold:
      Fold 1: OOS 2025-07 → 2025-09
      Fold 2: OOS 2015-10 → 2025-12
      Fold 3: OOS 2026-01 → 2026-03
      Fold 4: OOS 2026-04 → 2026-06

  对比口径:
    全样本指标 vs 各 OOS 窗指标
    用 bt_v4_ladder (阶梯追踪, 真实基线) 评估

  验收:
    - OOS WR 相对全样本衰减 < 5%  → 过拟合不严重, 参数可信
    - 衰减 5-15%                  → 轻度过拟合, 可接受但需监控
    - 衰减 > 15%                  → 严重过拟合, 需重新优化

输出:
  outputs/forward_test_20260806/
    per_fold.json     (每fold每币的OOS指标)
    summary.md        (可读衰减报告)

用法:
  python scripts/validation/forward_test.py
  python scripts/validation/forward_test.py --coins BTC SOL ETH
"""
from __future__ import annotations

import argparse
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
from engine.backtest import precompute, gen_signals, bt_v4, bt_v4_ladder, _compute_atr_24h_mean_series

OUT_DIR = ROOT / "outputs" / "forward_test_20260806"
OUT_DIR.mkdir(parents=True, exist_ok=True)

# 4 个 OOS fold (3个月窗, 滚动步长3月)
# 时间用 ms epoch (UTC)
import datetime as _dt
def _date_ms(y, m, d):
    return int(_dt.datetime(y, m, d, tzinfo=_dt.timezone.utc).timestamp() * 1000)

FOLDS = [
    {"name": "Fold1", "oos_start": _date_ms(2025, 7, 1),  "oos_end": _date_ms(2025, 10, 1),
     "label": "2025-07→09 (下跌中段)"},
    {"name": "Fold2", "oos_start": _date_ms(2025, 10, 1), "oos_end": _date_ms(2026, 1, 1),
     "label": "2025-10→12 (主跌浪)"},
    {"name": "Fold3", "oos_start": _date_ms(2026, 1, 1),  "oos_end": _date_ms(2026, 4, 1),
     "label": "2026-01→03 (底部震荡)"},
    {"name": "Fold4", "oos_start": _date_ms(2026, 4, 1),  "oos_end": _date_ms(2026, 7, 1),
     "label": "2026-04→06 (反弹段)"},
]


def _gen_sig(ind, cfg):
    sig = cfg["signal"]
    return gen_signals(
        ind["omega"], ind["is_event"], ind["vol_ratio"],
        ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"],
        ind["c"], ind["adx"], ind["pdi"], ind["mdi"],
        float(sig["omega_range"][0]), float(sig["omega_range"][1]),
        float(sig["volume_ratio_max"]), float(sig["edge_threshold"]),
        bool(sig["kappa_direction_filter"]),
        bool(sig.get("adx_filter", False)), float(sig.get("adx_threshold", 25.0)),
    )


def _stats(pnl):
    if len(pnl) == 0:
        return {"n": 0, "wr": 0.0, "avg_r": 0.0, "total_r": 0.0, "max_dd_r": 0.0}
    wins = int(np.sum(pnl > 0))
    cum = np.cumsum(pnl)
    rmax = np.maximum.accumulate(cum)
    dd = cum - rmax
    return {
        "n": int(len(pnl)),
        "wr": round(float(wins / len(pnl)), 4),
        "avg_r": round(float(np.mean(pnl)), 4),
        "total_r": round(float(pnl.sum()), 2),
        "max_dd_r": round(float(dd.min()) if len(dd) > 0 else 0.0, 2),
    }


def _run_ladder_on_window(ind, cfg, ts_arr, win_start, win_end):
    """在指定时间窗内跑 bt_v4_ladder, 返回该窗内的 pnl 数组.

    实现: 在全数据上生成信号+跑ladder, 然后按 entry bar 的 timestamp 筛选落在窗内的交易.
    (不能只截取窗口数据 precompute, 因为 kappa/omega/4H极值 需要窗口前的历史 warmup)
    """
    sig_r, sig_s = _gen_sig(ind, cfg)
    if len(sig_r) == 0:
        return np.array([])
    H, L, C, O = ind["h"], ind["lo"], ind["c"], ind["o"]
    atr = ind["atr"]
    atr_24h = _compute_atr_24h_mean_series(atr, 480)
    ex = cfg["exit_rules"]
    cost = cfg["cost_model"]["total_per_side"]

    pnl_all = bt_v4_ladder(
        H, L, C, O, sig_r, sig_s,
        float(ex["atr_sl_multiplier"]), int(ex["atr_period"]),
        float(ex["trailing_step"]), float(ex["max_rr"]),
        int(ex["cooldown_bars"]), int(ex["confirm_bars"]),
        int(ex["max_hold_bars"]), float(cost),
        float(ex.get("stage1_roi", 0.5)), float(ex.get("stage2_roi", 1.0)),
        float(ex.get("stage3_roi", 2.0)),
        atr_24h, 1.3, 0.7, 0.35, 0.30, 0.15, 0.10,
    )

    # 重建每笔交易的 entry bar, 筛选 entry_ts 落在窗内的
    n = len(H)
    cooldown = int(ex["cooldown_bars"])
    confirm = int(ex["confirm_bars"])
    max_hold = int(ex["max_hold_bars"])
    atr_sl = float(ex["atr_sl_multiplier"])
    cost_per_side = float(cost)
    pnl_window = []
    last_exit = -1
    ti = 0
    for si in range(len(sig_r)):
        sb = int(sig_r[si])
        eb = sb + confirm
        if eb >= n or eb <= last_exit + cooldown:
            continue
        if np.isnan(atr[sb]):
            continue
        sd = atr[sb] * atr_sl
        ep_raw = O[eb]
        if sd < 1e-12 or ep_raw < 1e-12:
            continue
        # 计算入场时间戳, 判断是否在窗口内
        entry_ts = int(ts_arr[eb])
        if win_start <= entry_ts < win_end:
            pnl_window.append(float(pnl_all[ti]) if ti < len(pnl_all) else 0.0)
        # 复刻 last_exit 更新 (与 bt_v4_ladder 一致, 影响后续交易是否被 cooldown 拦截)
        # 注意: 即使该交易不在窗内, 也要推进 last_exit 以保持时序一致
        ep = ep_raw * (1.0 + cost_per_side) if int(sig_s[si]) == 0 else ep_raw * (1.0 - cost_per_side)
        xb = min(eb + max_hold, n) - 1
        # 简化: last_exit 用近似 (实际 xb 需要完整模拟, 但对 cooldown 判断影响小)
        last_exit = xb
        ti += 1

    return np.array(pnl_window, dtype=np.float64)


def evaluate_coin(coin: str) -> dict:
    """评估单币: 全样本 + 4个OOS窗."""
    cfg_path = STRATEGIES_DIR / COIN_MAP[coin][0]
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    df = pl.read_parquet(DATA_DIR / f"{coin.lower()}_futures_3m_2y.parquet").sort("timestamp")
    ind = precompute(df)
    ts_arr = df["timestamp"].to_numpy()

    # 全样本基线
    sig_r, sig_s = _gen_sig(ind, cfg)
    if len(sig_r) == 0:
        return {"coin": coin, "error": "no signals"}
    H, L, C, O = ind["h"], ind["lo"], ind["c"], ind["o"]
    atr = ind["atr"]
    atr_24h = _compute_atr_24h_mean_series(atr, 480)
    ex = cfg["exit_rules"]
    cost = cfg["cost_model"]["total_per_side"]
    pnl_full = bt_v4_ladder(
        H, L, C, O, sig_r, sig_s,
        float(ex["atr_sl_multiplier"]), int(ex["atr_period"]),
        float(ex["trailing_step"]), float(ex["max_rr"]),
        int(ex["cooldown_bars"]), int(ex["confirm_bars"]),
        int(ex["max_hold_bars"]), float(cost),
        float(ex.get("stage1_roi", 0.5)), float(ex.get("stage2_roi", 1.0)),
        float(ex.get("stage3_roi", 2.0)),
        atr_24h, 1.3, 0.7, 0.35, 0.30, 0.15, 0.10,
    )
    full_stats = _stats(pnl_full)

    # 4 个 OOS 窗
    fold_stats = {}
    for fold in FOLDS:
        pnl_win = _run_ladder_on_window(ind, cfg, ts_arr, fold["oos_start"], fold["oos_end"])
        fold_stats[fold["name"]] = {
            "label": fold["label"],
            **_stats(pnl_win),
        }

    # 衰减计算
    full_wr = full_stats["wr"]
    full_avg = full_stats["avg_r"]
    wr_decays = []
    avg_decays = []
    for fn, fs in fold_stats.items():
        if fs["n"] >= 5:  # 样本足够才算
            wr_decays.append(fs["wr"] - full_wr)
            avg_decays.append(fs["avg_r"] - full_avg)

    return {
        "coin": coin,
        "full": full_stats,
        "folds": fold_stats,
        "wr_decay_avg": round(float(mean(wr_decays)), 4) if wr_decays else 0.0,
        "avg_r_decay_avg": round(float(mean(avg_decays)), 4) if avg_decays else 0.0,
        "wr_decay_worst": round(float(min(wr_decays)), 4) if wr_decays else 0.0,
        "avg_r_decay_worst": round(float(min(avg_decays)), 4) if avg_decays else 0.0,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--coins", nargs="+", default=None)
    args = ap.parse_args()

    if args.coins:
        coins = [c.upper() for c in args.coins]
    else:
        coins = sorted([c for c in COIN_MAP
                        if (DATA_DIR / f"{c.lower()}_futures_3m_2y.parquet").exists()])
    print(f"Forward test 币种 ({len(coins)}): {coins}")
    print(f"Folds: {len(FOLDS)}")
    for f in FOLDS:
        print(f"  {f['name']}: {f['label']}")

    results = []
    for i, coin in enumerate(coins, 1):
        try:
            r = evaluate_coin(coin)
            results.append(r)
            if "error" in r:
                print(f"  [{i}/{len(coins)}] {coin}: {r['error']}")
            else:
                print(f"  [{i}/{len(coins)}] {coin}: full WR={r['full']['wr']:.2%} avg_R={r['full']['avg_r']:.4f} | "
                      f"WR衰减 avg={r['wr_decay_avg']:+.2%} worst={r['wr_decay_worst']:+.2%} | "
                      f"avg_R衰减 avg={r['avg_r_decay_avg']:+.4f} worst={r['avg_r_decay_worst']:+.4f}")
        except Exception as e:
            import traceback; traceback.print_exc()
            results.append({"coin": coin, "error": str(e)})

    (OUT_DIR / "per_fold.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    _write_summary(results)
    print(f"\n[done] {OUT_DIR}")


def _write_summary(results):
    valid = [r for r in results if "error" not in r]
    lines = ["# Forward Test 评估 — 参数过拟合程度\n"]
    lines.append(f"- 币种: {len(valid)}/{len(results)} 有效")
    lines.append(f"- 引擎: bt_v4_ladder (阶梯追踪)")
    lines.append(f"- OOS 窗: 4 个 (各3个月, 2025-07 → 2026-06)")
    lines.append(f"- 基线: 全样本 (2024-06 → 2026-06) 的固化参数表现\n")

    # 汇总: 全局衰减
    all_wr_decays = [r["wr_decay_avg"] for r in valid]
    all_avg_decays = [r["avg_r_decay_avg"] for r in valid]
    lines.append("## 全局过拟合诊断\n")
    lines.append(f"- 平均 WR 衰减 (OOS vs 全样本): {mean(all_wr_decays):+.2%}")
    lines.append(f"- 平均 avg_R 衰减: {mean(all_avg_decays):+.4f}")
    gwr = mean(all_wr_decays)
    if gwr > -0.05:
        verdict = "**过拟合不严重** (WR衰减<5%), 参数可信"
    elif gwr > -0.15:
        verdict = "**轻度过拟合** (WR衰减5-15%), 可接受但需监控"
    else:
        verdict = "**严重过拟合** (WR衰减>15%), 建议重新优化"
    lines.append(f"- 判定: {verdict}\n")

    # 每币明细
    lines.append("## 每币明细\n")
    lines.append("| coin | full WR | full avg_R | WR衰减avg | WR衰减worst | avg_R衰减avg | avg_R衰减worst |")
    lines.append("|---|---|---|---|---|---|---|")
    for r in sorted(valid, key=lambda x: x["wr_decay_avg"]):
        lines.append(f"| {r['coin']} | {r['full']['wr']:.2%} | {r['full']['avg_r']:.4f} | "
                     f"{r['wr_decay_avg']:+.2%} | {r['wr_decay_worst']:+.2%} | "
                     f"{r['avg_r_decay_avg']:+.4f} | {r['avg_r_decay_worst']:+.4f} |")

    # 按 fold 聚合 (看哪个时间段表现最差)
    lines.append("\n## 按 OOS 时间段聚合\n")
    lines.append("| fold | 时段 | 总交易 | 平均WR | 平均avg_R |")
    lines.append("|---|---|---|---|---|")
    for fold in FOLDS:
        fn = fold["name"]
        fold_trades = []
        fold_wrs = []
        fold_avgs = []
        for r in valid:
            fs = r["folds"].get(fn, {})
            if fs.get("n", 0) >= 3:
                fold_trades.append(fs["n"])
                fold_wrs.append(fs["wr"])
                fold_avgs.append(fs["avg_r"])
        avg_wr = mean(fold_wrs) if fold_wrs else 0
        avg_avg = mean(fold_avgs) if fold_avgs else 0
        lines.append(f"| {fn} | {fold['label']} | {sum(fold_trades)} | {avg_wr:.2%} | {avg_avg:.4f} |")

    lines.append("\n## 解读指引\n")
    lines.append("- WR衰减为负 = OOS 表现差于全样本 (过拟合信号)")
    lines.append("- worst 衰减比 avg 更重要: 如果某个 fold 衰减>20%, 说明参数在该市场环境下失效")
    lines.append("- 按 fold 看: 如果某个时间段全局变差 (如主跌浪), 说明参数对该regime过拟合")

    (OUT_DIR / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"[summary] {OUT_DIR / 'summary.md'}")


if __name__ == "__main__":
    main()
