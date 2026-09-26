#!/usr/bin/env python3
"""
基线归因 — MR 策略在不同 BTC regime 下的表现
=============================================
回答核心问题:
  > 当前 24 币的 MR 策略, 在 BTC STRONG_BULL/BULL/NEUTRAL/BEAR/STRONG_BEAR
    五种市场状态下, 胜率/PnL/最大回撤/连续亏损 分别是多少?
  > MR 是不是真的在强趋势段亏钱?
  > bt_v4 (纯逻辑) 与 trader_parity (实盘多层出场) 的 regime 敏感性差异?

样本口径:
  - 数据: data/*_futures_3m_2y.parquet (2024-06 -> 2026-06, ~2年, 完整牛熊切换)
  - 交易入场时刻的 regime 作为该笔交易的 regime 归属
  - 两套引擎对比:
      bt_v4:            engine.backtest.bt_v4 (纯 ATR+trailing+max_rr+timeout)
      trader_parity:    engine.backtest.bt_v4_trader_parity_trace (走完整 trader.py)

输出:
  outputs/baseline_attribution_20260806/
    bt4_by_regime.json
    trader_parity_by_regime.json
    summary.md          (可读对比摘要)

用法:
  python scripts/validation/batch_regime_attribution.py
  python scripts/validation/batch_regime_attribution.py --coins BTC SOL ETH --engine bt4
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from collections import defaultdict
from pathlib import Path
from statistics import mean

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.coin_registry import COIN_MAP, STRATEGIES_DIR
from engine.backtest import precompute, gen_signals, bt_v4, bt_v4_trader_parity_trace

# regime 标签生成器 (本目录)
from scripts.validation.regime_labels import load_regime_labels, REGIME_GROUP

DATA_DIR = ROOT / "data"
OUT_DIR = ROOT / "outputs" / "baseline_attribution_20260806"
OUT_DIR.mkdir(parents=True, exist_ok=True)

REGIME_ORDER = ["STRONG_BULL", "BULL", "NEUTRAL", "BEAR", "STRONG_BEAR"]
GROUP_ORDER = ["TREND_UP", "RANGE", "TREND_DOWN"]


def _load_config(coin: str) -> dict:
    cfg_name = COIN_MAP.get(coin, ("", ""))[0]
    if not cfg_name:
        raise KeyError(f"coin {coin} not in COIN_MAP")
    p = STRATEGIES_DIR / cfg_name
    if not p.exists():
        raise FileNotFoundError(p)
    return json.loads(p.read_text(encoding="utf-8"))


def _load_2y_df(coin: str) -> pl.DataFrame:
    p = DATA_DIR / f"{coin.lower()}_futures_3m_2y.parquet"
    if not p.exists():
        raise FileNotFoundError(f"missing 2y parquet: {p}")
    df = pl.read_parquet(p).sort("timestamp")
    if df.height < 1000:
        raise ValueError(f"{p} rows too few: {df.height}")
    return df


def _attach_regime_to_trades(trades: list[dict], regime_df: pl.DataFrame) -> list[dict]:
    """给每笔交易打上入场时刻的 BTC regime 标签.

    trades 里 entry_ts 是 ms. 用 searchsorted 在 regime_df.timestamp 上定位.
    """
    if not trades:
        return trades
    ts_regime = regime_df["timestamp"].to_numpy()
    regime_col = regime_df["regime"].to_numpy()
    group_col = regime_df["regime_group"].to_numpy()
    for t in trades:
        ets = int(t.get("entry_ts", t.get("signal_ts", 0)) or 0)
        idx = int(np.searchsorted(ts_regime, ets, side="right") - 1)
        if idx < 0:
            idx = 0
        if idx >= len(regime_col):
            idx = len(regime_col) - 1
        t["regime"] = str(regime_col[idx])
        t["regime_group"] = str(group_col[idx])
    return trades


def _run_bt4(df: pl.DataFrame, cfg: dict, coin: str) -> list[dict]:
    """bt_v4 引擎: 纯 MR 逻辑. 返回带 entry/exit ts 的交易列表."""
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
        return []

    H = ind["h"]; L = ind["lo"]; C = ind["c"]; O = ind["o"]
    ts = df["timestamp"].to_numpy()
    confirm = int(ex["confirm_bars"])

    # 计算每笔的 entry/exit 时间戳 (bt_v4 内部不返回, 这里复刻其 entry/exit bar 逻辑)
    pnl = bt_v4(
        H, L, C, O, sig_r, sig_s,
        float(ex["atr_sl_multiplier"]), int(ex["atr_period"]),
        float(ex["trailing_step"]), float(ex["max_rr"]),
        int(ex["cooldown_bars"]), int(ex["confirm_bars"]),
        int(ex["max_hold_bars"]), float(cost),
    )

    # 重跑一次 trace 版拿到 entry/exit bar (用 bt_v4_entrybars_trace 的简化: 入场=信号bar+confirm)
    # 为避免 numba 重编译开销, 这里用 python 重算 entry/exit bar 对齐
    n = len(H)
    trades = []
    last_exit = -1
    atr = ind.get("atr")
    if atr is None:
        from engine.backtest import compute_atr_series
        atr = compute_atr_series(H, L, C, int(ex["atr_period"]))
    cooldown = int(ex["cooldown_bars"])
    max_hold = int(ex["max_hold_bars"])
    atr_sl = float(ex["atr_sl_multiplier"])
    trail_step = float(ex["trailing_step"])
    max_rr = float(ex["max_rr"])
    cost_per_side = float(cost)

    ti = 0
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
            "entry_bar": eb,
            "exit_bar": xb,
            "pnl_r": float(pr),
            "engine": "bt4",
        })
        ti += 1
    return trades


def _run_trader_parity(df: pl.DataFrame, cfg_path: str, coin: str) -> list[dict]:
    """trader_parity 引擎: 走完整 trader.py (含多层出场).

    注意: bt_v4_trader_parity_trace 签名要求 sig_r/sig_s, 但函数体内部
    完全用 trader.on_bar() 自己生成的信号 (带 alpha_override 等),
    传入的 sig_r/sig_s 不会被使用. 这里生成占位信号以满足签名.
    """
    ind = precompute(df)
    cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    sig = cfg["signal"]
    sig_r, sig_s = gen_signals(
        ind["omega"], ind["is_event"], ind["vol_ratio"],
        ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"],
        ind["c"], ind["adx"], ind["pdi"], ind["mdi"],
        float(sig["omega_range"][0]), float(sig["omega_range"][1]),
        float(sig["volume_ratio_max"]), float(sig["edge_threshold"]),
        bool(sig["kappa_direction_filter"]),
        bool(sig.get("adx_filter", False)), float(sig.get("adx_threshold", 25.0)),
    )
    # sig_r/sig_s 仅占位; 实际交易由 trader.on_bar 内部 _check_signal 决定
    if len(sig_r) == 0:
        sig_r = np.array([0], dtype=np.int64)
        sig_s = np.array([0], dtype=np.int64)
    prs, trades = bt_v4_trader_parity_trace(df, cfg_path, sig_r, sig_s, coin=coin)
    for t in trades:
        t["engine"] = "trader_parity"
    return trades


def _aggregate(trades: list[dict], key: str = "regime") -> dict:
    """按 key 分桶聚合. 返回 {bucket: stats}."""
    by_bucket: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        by_bucket[str(t.get(key, "UNKNOWN"))].append(t)

    out = {}
    for bucket in (REGIME_ORDER if key == "regime" else GROUP_ORDER):
        ts = by_bucket.get(bucket, [])
        out[bucket] = _stats(ts)
    # 加 total
    out["ALL"] = _stats(trades)
    return out


def _stats(trades: list[dict]) -> dict:
    if not trades:
        return {"count": 0, "win_rate": 0.0, "total_pnl_r": 0.0, "avg_pnl_r": 0.0,
                "max_consec_loss": 0, "max_drawdown_r": 0.0, "long_count": 0, "short_count": 0}
    pnls = [float(t["pnl_r"]) for t in trades]
    wins = sum(1 for p in pnls if p > 0)
    n = len(pnls)

    # 连续亏损
    max_cl = 0; cur_cl = 0
    for p in pnls:
        if p <= 0:
            cur_cl += 1; max_cl = max(max_cl, cur_cl)
        else:
            cur_cl = 0

    # 最大回撤 (R 累计曲线的峰谷)
    cum = np.cumsum(pnls)
    running_max = np.maximum.accumulate(cum)
    dd = cum - running_max
    max_dd = float(dd.min()) if len(dd) > 0 else 0.0

    longs = sum(1 for t in trades if str(t.get("side", "")).upper() == "LONG")
    shorts = sum(1 for t in trades if str(t.get("side", "")).upper() == "SHORT")

    return {
        "count": n,
        "win_rate": round(wins / n, 4),
        "total_pnl_r": round(sum(pnls), 4),
        "avg_pnl_r": round(mean(pnls), 4),
        "max_consec_loss": int(max_cl),
        "max_drawdown_r": round(max_dd, 4),
        "long_count": longs,
        "short_count": shorts,
    }


def _per_coin_breakdown(trades: list[dict]) -> dict:
    """按 (coin, regime) 分桶, 用于诊断单币异常."""
    by_cr: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for t in trades:
        by_cr[(str(t.get("coin", "")), str(t.get("regime", "")))].append(t)
    out = {}
    for (coin, regime), ts in sorted(by_cr.items()):
        out[f"{coin}|{regime}"] = _stats(ts)
    return out


def run_attribution(coins: list[str], engine: str, regime_df: pl.DataFrame) -> dict:
    """跑单引擎的归因. 返回完整结果 dict."""
    all_trades: list[dict] = []
    errors = {}
    for coin in coins:
        try:
            cfg = _load_config(coin)
            df = _load_2y_df(coin)
            if engine == "bt4":
                trades = _run_bt4(df, cfg, coin)
            else:
                cfg_path = str(STRATEGIES_DIR / COIN_MAP[coin][0])
                trades = _run_trader_parity(df, cfg_path, coin)
            trades = _attach_regime_to_trades(trades, regime_df)
            all_trades.extend(trades)
            print(f"  [{engine}] {coin}: {len(trades)} trades")
        except Exception as e:
            errors[coin] = f"{type(e).__name__}: {e}"
            traceback.print_exc()

    result = {
        "engine": engine,
        "total_trades": len(all_trades),
        "errors": errors,
        "by_regime": _aggregate(all_trades, "regime"),
        "by_regime_group": _aggregate(all_trades, "regime_group"),
        "per_coin_regime": _per_coin_breakdown(all_trades),
    }
    return result


def write_summary_md(bt4_res: dict, tp_res: dict, out_path: Path) -> None:
    """写可读对比摘要."""
    lines = []
    lines.append("# 基线归因 — MR 策略 Regime 敏感性\n")
    lines.append(f"- 数据: 2y parquet (2024-06 -> 2026-06)")
    lines.append(f"- BTC regime: 4H EMA50/200 + bias, 5档互斥")
    lines.append(f"- bt4 交易数: {bt4_res['total_trades']}  | trader_parity 交易数: {tp_res['total_trades']}")
    lines.append("")

    lines.append("## 按 regime 分桶 (核心结论)\n")
    lines.append("### bt4 (纯 MR 逻辑)\n")
    lines.append("| regime | n | WR | total_R | avg_R | max_CL | max_DD_R |")
    lines.append("|---|---|---|---|---|---|---|")
    for r in REGIME_ORDER + ["ALL"]:
        s = bt4_res["by_regime"].get(r, {})
        lines.append(f"| {r} | {s.get('count',0)} | {s.get('win_rate',0):.2%} | "
                     f"{s.get('total_pnl_r',0):.2f} | {s.get('avg_pnl_r',0):.4f} | "
                     f"{s.get('max_consec_loss',0)} | {s.get('max_drawdown_r',0):.2f} |")

    lines.append("")
    lines.append("### trader_parity (实盘多层出场)\n")
    lines.append("| regime | n | WR | total_R | avg_R | max_CL | max_DD_R |")
    lines.append("|---|---|---|---|---|---|---|")
    for r in REGIME_ORDER + ["ALL"]:
        s = tp_res["by_regime"].get(r, {})
        lines.append(f"| {r} | {s.get('count',0)} | {s.get('win_rate',0):.2%} | "
                     f"{s.get('total_pnl_r',0):.2f} | {s.get('avg_pnl_r',0):.4f} | "
                     f"{s.get('max_consec_loss',0)} | {s.get('max_drawdown_r',0):.2f} |")

    lines.append("")
    lines.append("## 趋势聚合 (TREND_UP / RANGE / TREND_DOWN)\n")
    lines.append("| engine | group | n | WR | total_R | avg_R | max_CL |")
    lines.append("|---|---|---|---|---|---|---|")
    for eng, res in [("bt4", bt4_res), ("tp", tp_res)]:
        for g in GROUP_ORDER + ["ALL"]:
            s = res["by_regime_group"].get(g, {})
            lines.append(f"| {eng} | {g} | {s.get('count',0)} | {s.get('win_rate',0):.2%} | "
                         f"{s.get('total_pnl_r',0):.2f} | {s.get('avg_pnl_r',0):.4f} | "
                         f"{s.get('max_consec_loss',0)} |")

    lines.append("")
    lines.append("## 关键观察 (Regime 敏感性诊断)\n")

    def _regime_sensitivity(res):
        """各 regime 的 avg_R 相对全局 avg_R 的偏离度, 以及 WR 偏离度.
        偏离越大 = MR 对该 regime 越敏感."""
        all_s = res.get("by_regime", {}).get("ALL", {})
        all_avg = all_s.get("avg_pnl_r", 0.0)
        all_wr = all_s.get("win_rate", 0.0)
        diag = {}
        for r in REGIME_ORDER:
            s = res.get("by_regime", {}).get(r, {})
            if s.get("count", 0) < 10:
                diag[r] = None
                continue
            avg_dev = s.get("avg_pnl_r", 0.0) - all_avg
            wr_dev = s.get("win_rate", 0.0) - all_wr
            diag[r] = {"avg_r_dev": round(avg_dev, 4), "wr_dev": round(wr_dev, 4),
                       "count": s.get("count", 0)}
        return diag

    def _trend_vs_range(res):
        """趋势段 vs 震荡段的 PnL 效率对比 (avg_R/交易).
        若趋势段 avg_R 显著低于震荡段, 说明 MR 在趋势中效率下降."""
        rg = res.get("by_regime_group", {})
        range_avg = rg.get("RANGE", {}).get("avg_pnl_r", 0.0)
        trend_up_avg = rg.get("TREND_UP", {}).get("avg_pnl_r", 0.0)
        trend_down_avg = rg.get("TREND_DOWN", {}).get("avg_pnl_r", 0.0)
        trend_avg = (trend_up_avg + trend_down_avg) / 2 if (trend_up_avg or trend_down_avg) else 0.0
        if range_avg > 0:
            efficiency_ratio = trend_avg / range_avg
        else:
            efficiency_ratio = 0.0
        return {"range_avg_r": round(range_avg, 4),
                "trend_avg_r": round(trend_avg, 4),
                "trend_vs_range_efficiency": round(efficiency_ratio, 4)}

    for name, res in [("bt4", bt4_res), ("trader_parity", tp_res)]:
        if not res.get("total_trades"):
            continue
        lines.append(f"### {name}\n")
        diag = _regime_sensitivity(res)
        lines.append("avg_R / WR 相对全局的偏离 (负=该 regime 弱于平均):")
        lines.append("| regime | n | avg_R偏离 | WR偏离 |")
        lines.append("|---|---|---|---|")
        for r in REGIME_ORDER:
            d = diag.get(r) if diag else None
            if d is None:
                lines.append(f"| {r} | <10 | - | - |")
            else:
                lines.append(f"| {r} | {d['count']} | {d['avg_r_dev']:+.4f} | {d['wr_dev']:+.2%} |")
        tvr = _trend_vs_range(res)
        lines.append("")
        lines.append(f"- 趋势段 vs 震荡段 PnL 效率: {tvr}")
        lines.append(f"  (efficiency < 1.0 = MR 在趋势中效率低于震荡; < 0.8 = 显著下降)")
        lines.append("")


    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n[summary] 已写入 {out_path}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--coins", nargs="+", default=None, help="指定币种, 默认全部有2y数据的")
    ap.add_argument("--engine", choices=["bt4", "trader_parity", "both"], default="both")
    ap.add_argument("--skip-trader", action="store_true", help="跳过 trader_parity (较慢)")
    args = ap.parse_args()

    # 确定币种
    if args.coins:
        coins = [c.upper() for c in args.coins]
    else:
        coins = []
        for coin in COIN_MAP:
            p = DATA_DIR / f"{coin.lower()}_futures_3m_2y.parquet"
            if p.exists():
                try:
                    # 验证可读
                    pl.read_parquet(p, n_rows=1)
                    coins.append(coin)
                except Exception:
                    print(f"[skip] {coin}: 2y parquet 损坏")
        coins.sort()
    print(f"待归因币种 ({len(coins)}): {coins}")

    regime_df = load_regime_labels()
    print(f"regime 标签: {regime_df.height} rows")

    bt4_res = None
    tp_res = None

    if args.engine in ("bt4", "both"):
        print("\n=== 引擎 1/2: bt4 (纯 MR 逻辑) ===")
        bt4_res = run_attribution(coins, "bt4", regime_df)
        out = OUT_DIR / "bt4_by_regime.json"
        out.write_text(json.dumps(bt4_res, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[bt4] 写入 {out}")

    if args.engine in ("trader_parity", "both") and not args.skip_trader:
        print("\n=== 引擎 2/2: trader_parity (实盘多层出场) ===")
        tp_res = run_attribution(coins, "trader_parity", regime_df)
        out = OUT_DIR / "trader_parity_by_regime.json"
        out.write_text(json.dumps(tp_res, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[trader_parity] 写入 {out}")

    if bt4_res and tp_res:
        write_summary_md(bt4_res, tp_res, OUT_DIR / "summary.md")
    elif bt4_res:
        # 只跑 bt4 时也写个精简摘要
        write_summary_md(bt4_res, {"by_regime": {}, "by_regime_group": {}, "total_trades": 0, "errors": {}}, OUT_DIR / "summary.md")

    print("\n完成.")


if __name__ == "__main__":
    main()
