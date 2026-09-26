#!/usr/bin/env python3
"""
阶梯追踪 parity 验证
====================
验证 bt_v4_ladder (新回测引擎) 是否正确反映了 Stage 阶梯追踪的收益,
并量化它与 bt4 (无阶梯) 和 trader_parity (实盘多层出场) 的差距.

三引擎对比:
  bt4:            无阶梯, 单一 trailing_step
  ladder:         Stage1/2/3 阶梯追踪 (新)
  trader_parity:  实盘完整出场 (Stage + GHOST_GUARD + BTC反转 + Harvest_V2)

预期:
  - ladder avg_R 显著高于 bt4 (阶梯让盈利单跑更久)
  - ladder avg_R 接近但低于 trader_parity (trader 多了实盘特有层)
  - ladder WR 略低于 bt4 (盈利单持有更久, 部分回撤变亏损)

用法:
  python scripts/validation/ladder_parity_check.py [COIN1 COIN2 ...]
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
from engine.backtest import (
    precompute, gen_signals, bt_v4, bt_v4_ladder_trace, bt_v4_trader_parity_trace,
    _compute_atr_24h_mean_series,
)

OUT_DIR = ROOT / "outputs" / "exit_divergence"
OUT_DIR.mkdir(parents=True, exist_ok=True)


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


def run_three_engines(coin: str) -> dict:
    cfg_path = STRATEGIES_DIR / COIN_MAP[coin][0]
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    df = pl.read_parquet(DATA_DIR / f"{coin.lower()}_futures_3m_2y.parquet").sort("timestamp")
    ind = precompute(df)
    sig_r, sig_s = _gen_sig(ind, cfg)
    ex = cfg["exit_rules"]
    cost = cfg["cost_model"]["total_per_side"]
    H, L, C, O = ind["h"], ind["lo"], ind["c"], ind["o"]

    ex_args = (
        float(ex["atr_sl_multiplier"]), int(ex["atr_period"]),
        float(ex["trailing_step"]), float(ex["max_rr"]),
        int(ex["cooldown_bars"]), int(ex["confirm_bars"]),
        int(ex["max_hold_bars"]), float(cost),
    )

    # bt4
    pnl_bt4 = bt_v4(H, L, C, O, sig_r, sig_s, *ex_args)

    # ladder
    pnl_ldr, trades_ldr = bt_v4_ladder_trace(df, str(cfg_path), sig_r, sig_s, coin=coin)

    # trader_parity
    sig_r_tp = sig_r if len(sig_r) > 0 else np.array([0], dtype=np.int64)
    sig_s_tp = sig_s if len(sig_s) > 0 else np.array([0], dtype=np.int64)
    pnl_tp, trades_tp = bt_v4_trader_parity_trace(df, str(cfg_path), sig_r_tp, sig_s_tp, coin=coin)

    def _m(p):
        if len(p) == 0:
            return {"n": 0, "avg": 0, "total": 0, "wr": 0, "max": 0, "min": 0}
        return {
            "n": len(p), "avg": round(float(np.mean(p)), 4),
            "total": round(float(p.sum()), 2),
            "wr": round(float(np.mean(p > 0)), 4),
            "max": round(float(p.max()), 2), "min": round(float(p.min()), 2),
        }

    return {
        "coin": coin,
        "bt4": _m(pnl_bt4),
        "ladder": _m(pnl_ldr),
        "trader": _m(np.asarray(pnl_tp, dtype=np.float64)),
        "ladder_vs_bt4_avg_pct": round((np.mean(pnl_ldr) / np.mean(pnl_bt4) - 1) * 100, 1) if len(pnl_bt4) and np.mean(pnl_bt4) != 0 else 0,
        "ladder_vs_trader_avg_pct": round((np.mean(pnl_ldr) / np.mean(pnl_tp) - 1) * 100, 1) if len(pnl_tp) and np.mean(pnl_tp) != 0 else 0,
    }


def main():
    coins = [c.upper() for c in sys.argv[1:]] or ["BTC", "SOL", "ETH", "DOGE", "LINK", "TIA"]
    results = []
    for coin in coins:
        try:
            print(f"\n=== {coin} ===")
            r = run_three_engines(coin)
            results.append(r)
            print(f"  bt4:     n={r['bt4']['n']:>4d} avg_R={r['bt4']['avg']:.4f} total={r['bt4']['total']:>7.1f} WR={r['bt4']['wr']:.2%} max={r['bt4']['max']:.2f}")
            print(f"  ladder:  n={r['ladder']['n']:>4d} avg_R={r['ladder']['avg']:.4f} total={r['ladder']['total']:>7.1f} WR={r['ladder']['wr']:.2%} max={r['ladder']['max']:.2f}")
            print(f"  trader:  n={r['trader']['n']:>4d} avg_R={r['trader']['avg']:.4f} total={r['trader']['total']:>7.1f} WR={r['trader']['wr']:.2%} max={r['trader']['max']:.2f}")
            print(f"  ladder vs bt4: avg_R {r['ladder_vs_bt4_avg_pct']:+.1f}% | ladder vs trader: avg_R {r['ladder_vs_trader_avg_pct']:+.1f}%")
        except Exception as e:
            import traceback; traceback.print_exc()

    (OUT_DIR / "ladder_parity.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    # 摘要
    lines = ["# 阶梯追踪 Parity 验证\n"]
    lines.append("三引擎对比: bt4(无阶梯) vs ladder(Stage1/2/3) vs trader_parity(实盘完整)\n")
    lines.append("| coin | bt4 avg | ladder avg | trader avg | ladder vs bt4 | ladder vs trader |")
    lines.append("|---|---|---|---|---|---|")
    for r in results:
        lines.append(f"| {r['coin']} | {r['bt4']['avg']:.4f} | {r['ladder']['avg']:.4f} | "
                     f"{r['trader']['avg']:.4f} | {r['ladder_vs_bt4_avg_pct']:+.1f}% | "
                     f"{r['ladder_vs_trader_avg_pct']:+.1f}% |")
    lines.append("")
    lines.append("**预期**: ladder avg_R 显著高于 bt4 (+30~50%), 低于但接近 trader (-10~20%, 因 trader 多实盘特有层)")
    (OUT_DIR / "ladder_parity_summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"\n[done] {OUT_DIR}")


if __name__ == "__main__":
    main()
