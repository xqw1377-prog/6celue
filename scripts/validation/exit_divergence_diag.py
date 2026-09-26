#!/usr/bin/env python3
"""
回测 vs 实盘出场逻辑分叉诊断
=============================
对同一币同一数据, 精确对比 bt4 (纯MR出场) 与 trader_parity (实盘多层出场)
的每笔交易, 找出它们在哪里分叉, 量化分叉对 PnL 的影响.

输出:
  outputs/exit_divergence/{coin}_divergence.json
  outputs/exit_divergence/summary.md
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from statistics import mean

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.coin_registry import COIN_MAP, STRATEGIES_DIR, DATA_DIR
from engine.backtest import precompute, gen_signals, bt_v4, bt_v4_trader_parity_trace

OUT_DIR = ROOT / "outputs" / "exit_divergence"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def run_bt4_trades(df, cfg, coin):
    """bt4: 返回带 entry_ts/exit_ts/pnl_r/exit_reason 的交易."""
    ind = precompute(df)
    sig = cfg["signal"]; ex = cfg["exit_rules"]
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
    n = len(H)
    atr = ind["atr"]
    cooldown = int(ex["cooldown_bars"]); confirm = int(ex["confirm_bars"])
    max_hold = int(ex["max_hold_bars"]); atr_sl = float(ex["atr_sl_multiplier"])
    trail_step = float(ex["trailing_step"]); max_rr = float(ex["max_rr"])
    cost_per_side = float(cost)
    trades = []; last_exit = -1
    for si in range(len(sig_r)):
        sb = int(sig_r[si]); side = int(sig_s[si]); eb = sb + confirm
        if eb >= n or eb <= last_exit + cooldown: continue
        if np.isnan(atr[sb]): continue
        sd = atr[sb] * atr_sl; ep_raw = O[eb]
        if sd < 1e-12 or ep_raw < 1e-12: continue
        ep = ep_raw * (1.0 + cost_per_side) if side == 0 else ep_raw * (1.0 - cost_per_side)
        tsl = ep - sd if side == 0 else ep + sd
        best_r = 0.0; xb = min(eb + max_hold, n) - 1; exited = False; pr = 0.0; reason = "TIMEOUT"
        for k in range(eb, min(eb + max_hold, n)):
            if side == 0:
                if L[k] <= tsl:
                    pr = max(best_r - trail_step, 0.0) if best_r > 0 else -1.0
                    reason = "TRAIL" if best_r >= trail_step else "STOP"
                    xb = k; exited = True; break
                cr = (H[k] - ep) / sd
            else:
                if H[k] >= tsl:
                    pr = max(best_r - trail_step, 0.0) if best_r > 0 else -1.0
                    reason = "TRAIL" if best_r >= trail_step else "STOP"
                    xb = k; exited = True; break
                cr = (ep - L[k]) / sd
            if cr > best_r:
                best_r = cr
                if best_r >= trail_step:
                    tsl = (ep + (best_r - trail_step) * sd) if side == 0 else (ep - (best_r - trail_step) * sd)
            if best_r >= max_rr:
                pr = max_rr - trail_step; reason = "MAX_RR"
                xb = k; exited = True; break
        if not exited:
            pr = ((C[xb] - ep) / sd) if side == 0 else ((ep - C[xb]) / sd)
        pr -= ep * cost_per_side / sd
        last_exit = xb
        trades.append({
            "coin": coin, "side": "LONG" if side == 0 else "SHORT",
            "entry_bar": eb, "exit_bar": xb,
            "entry_ts": int(ts[eb]), "exit_ts": int(ts[xb]),
            "pnl_r": float(pr), "best_r": float(best_r),
            "exit_reason": reason, "engine": "bt4",
        })
    return trades


def run_trader_trades(df, cfg_path, coin):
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
    if len(sig_r) == 0:
        sig_r = np.array([0], dtype=np.int64); sig_s = np.array([0], dtype=np.int64)
    prs, trades = bt_v4_trader_parity_trace(df, cfg_path, sig_r, sig_s, coin=coin)
    out = []
    for t in trades:
        out.append({
            "coin": coin, "side": t.get("side", ""),
            "entry_ts": int(t.get("entry_ts", t.get("signal_ts", 0))),
            "exit_ts": int(t.get("exit_ts", 0)),
            "pnl_r": float(t.get("pnl_r", 0)),
            "exit_reason": str(t.get("event", "UNKNOWN")),
            "engine": "trader",
        })
    return out


def match_trades(bt4_trades, tp_trades):
    """按 entry_ts 匹配两边的交易 (允许 trader 少信号)."""
    tp_by_entry = {t["entry_ts"]: t for t in tp_trades}
    matched = []; bt4_only = []; tp_only = []
    for bt in bt4_trades:
        tp = tp_by_entry.get(bt["entry_ts"])
        if tp:
            matched.append((bt, tp))
        else:
            bt4_only.append(bt)
    bt_entry_set = {t["entry_ts"] for t in bt4_trades}
    for tp in tp_trades:
        if tp["entry_ts"] not in bt_entry_set:
            tp_only.append(tp)
    return matched, bt4_only, tp_only


def diagnose_coin(coin):
    cfg_path = STRATEGIES_DIR / COIN_MAP[coin][0]
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    df = pl.read_parquet(DATA_DIR / f"{coin.lower()}_futures_3m_2y.parquet").sort("timestamp")
    bt4 = run_bt4_trades(df, cfg, coin)
    tp = run_trader_trades(df, str(cfg_path), coin)
    matched, bt4_only, tp_only = match_trades(bt4, tp)

    # 分析匹配交易的分叉
    divergences = []
    for bt, tr in matched:
        pnl_diff = tr["pnl_r"] - bt["pnl_r"]
        exit_bar_diff = 0
        # exit_ts diff (bars)
        exit_divergences = []
        divergences.append({
            "entry_ts": bt["entry_ts"],
            "side": bt["side"],
            "bt4_pnl": round(bt["pnl_r"], 4),
            "trader_pnl": round(tr["pnl_r"], 4),
            "pnl_diff": round(pnl_diff, 4),
            "bt4_reason": bt["exit_reason"],
            "trader_reason": tr["exit_reason"],
        })

    # 统计
    bt4_pnls = [b["pnl_r"] for b, t in matched]
    tp_pnls = [t["pnl_r"] for b, t in matched]
    diffs = [t["pnl_r"] - b["pnl_r"] for b, t in matched]

    # 按 trader exit reason 聚合分叉
    by_reason = {}
    for b, t in matched:
        r = t["exit_reason"]
        if r not in by_reason:
            by_reason[r] = {"count": 0, "total_diff": 0.0, "bt4_pnl": 0.0, "trader_pnl": 0.0}
        by_reason[r]["count"] += 1
        by_reason[r]["total_diff"] += (t["pnl_r"] - b["pnl_r"])
        by_reason[r]["bt4_pnl"] += b["pnl_r"]
        by_reason[r]["trader_pnl"] += t["pnl_r"]

    result = {
        "coin": coin,
        "bt4_trades": len(bt4),
        "trader_trades": len(tp),
        "matched": len(matched),
        "bt4_only": len(bt4_only),
        "trader_only": len(tp_only),
        "bt4_matched_total_r": round(sum(bt4_pnls), 4) if bt4_pnls else 0,
        "trader_matched_total_r": round(sum(tp_pnls), 4) if tp_pnls else 0,
        "matched_total_diff": round(sum(diffs), 4) if diffs else 0,
        "avg_diff_per_trade": round(mean(diffs), 4) if diffs else 0,
        "by_trader_reason": {
            r: {"count": v["count"],
                "avg_diff": round(v["total_diff"] / v["count"], 4),
                "bt4_total_r": round(v["bt4_pnl"], 4),
                "trader_total_r": round(v["trader_pnl"], 4)}
            for r, v in sorted(by_reason.items(), key=lambda x: -x[1]["count"])
        },
    }
    return result, divergences


def main():
    coins = sys.argv[1:] if len(sys.argv) > 1 else ["BTC", "SOL", "ETH", "DOGE", "LINK"]
    coins = [c.upper() for c in coins]
    all_results = []
    all_div = []
    for coin in coins:
        try:
            print(f"\n=== {coin} ===")
            r, div = diagnose_coin(coin)
            all_results.append(r)
            all_div.extend(div[:50])  # 每币存前50条样本
            print(f"  bt4={r['bt4_trades']} trader={r['trader_trades']} matched={r['matched']}")
            print(f"  matched总R: bt4={r['bt4_matched_total_r']} trader={r['trader_matched_total_r']} 差={r['matched_total_diff']}")
            print(f"  每笔平均差: {r['avg_diff_per_trade']}")
            print(f"  trader出场原因分布:")
            for reason, s in list(r["by_trader_reason"].items())[:8]:
                print(f"    {reason:28s} n={s['count']:>4d} avg_diff={s['avg_diff']:+.4f} bt4_R={s['bt4_total_r']:+.2f} trader_R={s['trader_total_r']:+.2f}")
        except Exception as e:
            import traceback; traceback.print_exc()

    (OUT_DIR / "diagnosis.json").write_text(
        json.dumps({"results": all_results, "sample_divergences": all_div},
                   ensure_ascii=False, indent=2), encoding="utf-8")

    # 汇总摘要
    lines = ["# 回测 vs 实盘出场逻辑分叉诊断\n"]
    lines.append("| coin | bt4笔数 | trader笔数 | 匹配 | bt4总R | trader总R | 差值 | 每笔差 |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for r in all_results:
        lines.append(f"| {r['coin']} | {r['bt4_trades']} | {r['trader_trades']} | {r['matched']} | "
                     f"{r['bt4_matched_total_r']:.2f} | {r['trader_matched_total_r']:.2f} | "
                     f"{r['matched_total_diff']:+.2f} | {r['avg_diff_per_trade']:+.4f} |")
    lines.append("")
    lines.append("## trader 出场原因聚合 (按币)\n")
    for r in all_results:
        lines.append(f"### {r['coin']}\n")
        lines.append("| reason | n | avg_diff | bt4_R | trader_R |")
        lines.append("|---|---|---|---|---|")
        for reason, s in list(r["by_trader_reason"].items())[:8]:
            lines.append(f"| {reason} | {s['count']} | {s['avg_diff']:+.4f} | {s['bt4_total_r']:+.2f} | {s['trader_total_r']:+.2f} |")
        lines.append("")
    (OUT_DIR / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"\n[done] {OUT_DIR}")


if __name__ == "__main__":
    main()
