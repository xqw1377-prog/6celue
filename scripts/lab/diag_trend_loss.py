#!/usr/bin/env python3
"""diag_trend_loss.py — 诊断：趋势行情中逆势开仓亏损问题
========================================================

分析 state_live/trades.jsonl 中重启后（2026-08-15 起）的真实成交：
  1. 多空方向分布与各自胜率/PnL
  2. 从 state_live/signals.jsonl 按 symbol+时间窗关联开仓信号（omega/tier）
  3. BTC bias 自算：开仓前 12h BTC 涨跌 >±1% 判 LONG/SHORT，否则 FLAT
  4. 交叉统计：顺势 vs 逆势 的 WR / PnL，验证"强市全开空且亏损"

用法: python scripts/lab/diag_trend_loss.py [--since 2026-08-15]
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[2]
TRADES = ROOT / "state_live/trades.jsonl"
SIGNALS = ROOT / "state_live/signals.jsonl"
BTC = ROOT / "data/btc_futures_3m_2y.parquet"

BTC_LOOKBACK_H = 12.0   # 开仓前回看窗口
BTC_TREND_THR = 0.01    # ±1% 以上判趋势


def load_trades(since_ts: float) -> list[dict]:
    out = []
    for line in TRADES.read_text(encoding="utf-8", errors="replace").strip().splitlines():
        try:
            r = json.loads(line)
        except Exception:
            continue
        if str(r.get("signal_type", "")) != "V5":
            continue  # 排除 V5_HIST_SYNC / V5_SYNC_* 同步记录
        if not r.get("closed_at"):
            continue
        if float(r.get("opened_at") or 0) < since_ts:
            continue
        out.append(r)
    return out


def load_signals_by_symbol() -> dict[str, list[dict]]:
    idx: dict[str, list[dict]] = {}
    if not SIGNALS.exists():
        return idx
    for line in SIGNALS.read_text(encoding="utf-8", errors="replace").strip().splitlines():
        try:
            r = json.loads(line)
        except Exception:
            continue
        if str(r.get("action", "")).lower() not in ("pending", "executed"):
            continue
        sym = str(r.get("symbol", "")).upper()
        if sym:
            idx.setdefault(sym, []).append(r)
    return idx


def load_btc() -> pl.DataFrame | None:
    """本地 BTC 数据可能落后于当前; 仅用于能覆盖的时间段"""
    if not BTC.exists():
        return None
    df = pl.read_parquet(BTC)
    if "ts_ms" not in df.columns:
        df = df.with_columns((pl.col("timestamp")).alias("ts_ms"))
    return df


def btc_bias_at(df: pl.DataFrame | None, ts: float) -> tuple[str, float]:
    """开仓前 12h BTC 涨跌 -> (LONG/SHORT/FLAT/NA, chg)"""
    if df is None:
        return "NA", 0.0
    m0, m1 = int((ts - BTC_LOOKBACK_H * 3600) * 1000), int(ts * 1000)
    seg = df.filter((pl.col("ts_ms") >= m0) & (pl.col("ts_ms") <= m1))
    if seg.height < 10:
        return "NA", 0.0
    p0 = float(seg["open"][0])
    p1 = float(seg["close"][-1])
    chg = p1 / p0 - 1.0
    if chg > BTC_TREND_THR:
        return "LONG", chg
    if chg < -BTC_TREND_THR:
        return "SHORT", chg
    return "FLAT", chg


def stat(recs: list[dict]) -> dict:
    n = len(recs)
    if n == 0:
        return {"n": 0}
    wins = sum(1 for r in recs if float(r.get("pnl_usd") or 0) > 0)
    pnl = sum(float(r.get("pnl_usd") or 0) - float(r.get("fee_usd") or 0) for r in recs)
    return {"n": n, "wr": wins / n, "net_pnl": pnl}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-08-15")
    args = ap.parse_args()
    since_ts = datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()

    sig_idx = load_signals_by_symbol()
    btc_df = load_btc()
    trades = load_trades(since_ts)
    n_sig = sum(len(v) for v in sig_idx.values())
    print(f"自 {args.since} 起真实成交: {len(trades)} 笔（signals pending/executed {n_sig} 条）\n")
    if not trades:
        return

    # 方向分布
    longs = [t for t in trades if str(t.get("side", "")).upper() in ("BUY", "LONG")]
    shorts = [t for t in trades if str(t.get("side", "")).upper() in ("SELL", "SHORT")]
    print(f"{'方向':6s}{'n':>5s}{'WR':>8s}{'净PnL':>10s}")
    for name, grp in (("LONG", longs), ("SHORT", shorts)):
        s = stat(grp)
        if s["n"]:
            print(f"{name:6s}{s['n']:>5d}{s['wr']*100:>7.1f}%{s['net_pnl']:>10.2f}")

    # 与开仓时刻 BTC bias 交叉（本地 BTC 数据自算）
    buckets: dict[str, list[dict]] = {}
    for t in trades:
        side = "LONG" if str(t.get("side", "")).upper() in ("BUY", "LONG") else "SHORT"
        # 关联开仓信号: 同 symbol 且 timestamp 在 opened_at 前 2h 内最近一条
        sym = str(t.get("symbol", "")).upper()
        opened = float(t.get("opened_at") or 0)
        cands = [s for s in sig_idx.get(sym, [])
                 if 0 <= opened - float(s.get("timestamp") or 0) <= 7200]
        sig = max(cands, key=lambda s: s.get("timestamp") or 0) if cands else {}
        t["_omega"] = sig.get("omega")
        t["_tier"] = sig.get("signal_tier")
        btc_bias, chg = btc_bias_at(btc_df, opened)
        t["_btc_bias"] = btc_bias
        t["_btc_chg"] = chg
        if btc_bias not in ("LONG", "SHORT"):
            buckets.setdefault("震荡/未知", []).append(t)
            continue
        if btc_bias == side:
            key = f"顺势(BTC {btc_bias})"
        else:
            key = "逆势(空对BTC UP)" if side == "SHORT" else "逆势(多对BTC DOWN)"
        buckets.setdefault(key, []).append(t)

    print(f"\n{'类别':18s}{'n':>5s}{'WR':>8s}{'净PnL':>10s}")
    for key in sorted(buckets):
        s = stat(buckets[key])
        print(f"{key:18s}{s['n']:>5d}{s['wr']*100:>7.1f}%{s['net_pnl']:>10.2f}")

    # 全部成交明细（近期样本少，全量展示）
    trades_sorted = sorted(trades, key=lambda x: x.get("opened_at") or 0)
    print(f"\n成交明细（{len(trades_sorted)} 笔）:")
    print(f"{'symbol':12s}{'side':6s}{'开仓时间':14s}{'tier':>5s}{'omega':>7s}{'BTCbias':>9s}{'BTC12h':>8s}{'PnL':>9s}{'result':>8s}")
    for t in trades_sorted:
        ts = datetime.fromtimestamp(float(t["opened_at"]), tz=timezone.utc).strftime("%m-%d %H:%M")
        pnl = float(t.get("pnl_usd") or 0) - float(t.get("fee_usd") or 0)
        om = t.get("_omega")
        om_s = f"{float(om):.1f}" if om is not None else "-"
        print(f"{t['symbol']:12s}{t['side']:6s}{ts:14s}{str(t.get('_tier') or '-'):>5s}{om_s:>7s}"
              f"{str(t.get('_btc_bias') or 'NA'):>9s}{t.get('_btc_chg', 0)*100:>7.2f}%{pnl:>9.2f}{str(t.get('outcome','')):>8s}")


if __name__ == "__main__":
    main()
