#!/usr/bin/env python3
"""diag_ct_momentum.py — 回测样本中"BTC 强动量下逆势单"表现分析
================================================================

复刻 bt_v4 出场循环并记录每笔 (entry_bar, side, R)，
叠加 BTC 12h 动量（±1% 判强），交叉统计:
  - 震荡市: 全部单 WR / avg_R
  - 强动量顺势 / 强动量逆势: WR / avg_R / total_R

若"强动量逆势"显著为负 → 加 V5_STRONG_MOMENTUM_BLOCK_CT 闸门是纯增益。

用法: python scripts/lab/diag_ct_momentum.py [--coins BTC ETH SOL AVAX ...]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.backtest import filter_signals_post_vpe, gen_edge_touch_signals, precompute, vpe_filter_signals  # noqa: E402
from engine.coin_registry import COIN_MAP  # noqa: E402
from run_v5 import load_config, load_data  # noqa: E402

BARS_12H = 240          # 3m bar
MOM_THR = 0.01          # BTC 12h ±1% 判强动量


def _apply_env(cfg: dict) -> dict:
    import os
    prev = {}
    for section in ("vpe_profile", "offline_env"):
        for k, v in (cfg.get(section) or {}).items():
            if k not in prev:
                prev[k] = os.environ.get(k)
            os.environ[k] = str(v)
    return prev


def _restore_env(prev: dict) -> None:
    import os
    for k, old in prev.items():
        if old is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = old


def bt_v4_traced(H, L, C, O, sig_r, sig_s, atr_sl, atr_period, trail_step,
                 max_rr, cooldown, confirm_bars, max_hold_bars, cost_per_side):
    """复刻 bt_v4, 返回 (entry_bar[], side[], pnl_r[])"""
    n = len(H)
    tr = np.empty(n)
    tr[0] = H[0] - L[0]
    for i in range(1, n):
        tr[i] = max(H[i] - L[i], abs(H[i] - C[i - 1]), abs(L[i] - C[i - 1]))
    atr = np.full(n, np.nan)
    cs = np.cumsum(tr)
    for i in range(atr_period - 1, n):
        atr[i] = (cs[i] - cs[i - atr_period]) / atr_period

    eb_out, sd_out, pr_out = [], [], []
    last_exit = -1
    for si in range(len(sig_r)):
        sb = int(sig_r[si]); side = int(sig_s[si])
        eb = sb + confirm_bars
        if eb >= n or eb <= last_exit + cooldown:
            continue
        if np.isnan(atr[sb]):
            continue
        ep_raw = O[eb]
        sd = atr[sb] * atr_sl
        if sd < 1e-12 or ep_raw < 1e-12:
            continue
        ep = ep_raw * (1.0 + cost_per_side) if side == 0 else ep_raw * (1.0 - cost_per_side)
        best_r = 0.0
        tsl = ep - sd if side == 0 else ep + sd
        pr = 0.0
        xb = min(eb + max_hold_bars, n) - 1
        exited = False
        for k in range(eb, min(eb + max_hold_bars, n)):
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
                    new_tsl = ep + (best_r - trail_step) * sd if side == 0 else ep - (best_r - trail_step) * sd
                    if (side == 0 and new_tsl > tsl) or (side == 1 and new_tsl < tsl):
                        tsl = new_tsl
            if best_r >= max_rr:
                pr = max_rr - trail_step
                xb = k; exited = True; break
        if not exited:
            pr = (C[xb] - ep) / sd if side == 0 else (ep - C[xb]) / sd
        pr -= ep * cost_per_side / sd
        last_exit = xb
        eb_out.append(eb); sd_out.append(side); pr_out.append(pr)
    return np.array(eb_out, dtype=np.int64), np.array(sd_out, dtype=np.int64), np.array(pr_out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--coins", nargs="+", default=None)
    args = ap.parse_args()
    coins = [c.upper() for c in args.coins] if args.coins else sorted(COIN_MAP.keys())

    btc = pl.read_parquet(ROOT / "data/btc_futures_3m_2y.parquet")
    ts_col = "timestamp" if "timestamp" in btc.columns else "ts_ms"
    btc_ts = btc[ts_col].to_numpy().astype(np.int64)
    btc_close = btc["close"].to_numpy().astype(np.float64)
    # BTC 12h 动量序列
    btc_mom = np.full(len(btc_close), np.nan)
    btc_mom[BARS_12H:] = btc_close[BARS_12H:] / btc_close[:-BARS_12H] - 1.0

    # 多阈值分层: 各阈值下的 CT/WT 统计
    thr_list = [0.01, 0.02, 0.03, 0.05]
    agg: dict[str, list[float]] = {f"{t:.2f}|{k}": [] for t in thr_list for k in ("flat", "ct", "wt")}
    raw: list[tuple[float, int, float, float]] = []  # (mom, side, r, omega)
    for coin in coins:
        try:
            cfg = load_config(coin)
        except Exception:
            continue
        prev = _apply_env(cfg)
        try:
            df = load_data(coin)
            ind = precompute(df)
            sig_cfg = cfg["signal"]
            ex_cfg = cfg["exit_rules"]
            sr, ss = gen_edge_touch_signals(ind["h_max_4h"], ind["l_min_4h"], ind["c"],
                                            float(sig_cfg["edge_threshold"]))
            sr, ss, _ = vpe_filter_signals(ind["o"], ind["h"], ind["lo"], ind["c"],
                                           ind["v"], ind["regime_state"], sr, ss)
            om_lo, om_hi = [float(x) for x in sig_cfg["omega_range"]]
            sr, ss = filter_signals_post_vpe(
                sr, ss, ind["omega"], ind["is_event"], ind["vol_ratio"], ind["kappa_mom5"],
                ind["adx"], ind["pdi"], ind["mdi"],
                om_lo, om_hi, float(sig_cfg["volume_ratio_max"]),
                bool(sig_cfg.get("kappa_direction_filter", True)),
                bool(sig_cfg.get("adx_filter", False)), float(sig_cfg.get("adx_threshold", 25.0)),
            )
            eb, sd, pr = bt_v4_traced(
                ind["h"], ind["lo"], ind["c"], ind["o"], sr, ss,
                float(ex_cfg["atr_sl_multiplier"]), int(ex_cfg.get("atr_period", 60)),
                float(ex_cfg["trailing_step"]), float(ex_cfg["max_rr"]),
                int(ex_cfg["cooldown_bars"]), int(ex_cfg.get("confirm_bars", 1)),
                int(ex_cfg["max_hold_bars"]), float(cfg["cost_model"]["total_per_side"]),
            )
            if len(eb) == 0:
                continue
            # 币种 bar 时间戳
            coin_ts = df[ts_col].to_numpy().astype(np.int64) if ts_col in df.columns else df["timestamp"].to_numpy().astype(np.int64)
            entry_ts = coin_ts[eb]
            om_e = ind["omega"][eb]
            # 映射到 BTC 动量: searchsorted
            bi = np.searchsorted(btc_ts, entry_ts, side="right") - 1
            mom = np.array([btc_mom[b] if 0 <= b < len(btc_mom) else np.nan for b in bi])
            for m, s, r, om in zip(mom, sd, pr, om_e):
                raw.append((float(m), int(s), float(r), float(om)))
        finally:
            _restore_env(prev)

    for m, s, r, _om in raw:
        for t in thr_list:
            if np.isnan(m) or abs(m) < t:
                agg[f"{t:.2f}|flat"].append(r)
            elif (m > 0 and s == 1) or (m < 0 and s == 0):
                agg[f"{t:.2f}|ct"].append(r)
            else:
                agg[f"{t:.2f}|wt"].append(r)

    print(f"样本总数 {len(raw)} 笔 | 各阈值下强动量逆势(CT)/顺势(WT)表现:\n")
    print(f"{'阈值':>6s}{'类别':12s}{'n':>6s}{'WR':>8s}{'avg_R':>8s}{'total_R':>9s}")
    for t in thr_list:
        for key, name in (("wt", "顺势"), ("ct", "逆势")):
            v = np.array(agg[f"{t:.2f}|{key}"])
            if len(v) == 0:
                continue
            wr = float(np.mean(v > 0))
            print(f"{t*100:>5.0f}%{name:12s}{len(v):>6d}{wr*100:>7.1f}%{v.mean():>8.4f}{v.sum():>9.1f}")
        print()

    # 模拟新闸门: |mom|>=GATE_THR 且逆势且 omega<GATE_OM → 拦截
    gate_thr = 0.03
    gate_om = 3.5
    kept, blocked = [], []
    for m, s, r, om in raw:
        is_ct = (not np.isnan(m)) and ((m > 0 and s == 1) or (m < 0 and s == 0))
        if is_ct and abs(m) >= gate_thr and (not np.isfinite(om) or om < gate_om):
            blocked.append(r)
        else:
            kept.append(r)
    k, b = np.array(kept), np.array(blocked)
    print(f"闸门模拟 (|mom12h|>={gate_thr*100:.0f}% 且逆势且 omega<{gate_om}):")
    print(f"  拦截 {len(b)} 笔: WR {np.mean(b > 0)*100:.1f}%, avg_R {b.mean():+.4f}, total_R {b.sum():+.1f}" if len(b) else "  拦截 0 笔")
    print(f"  保留 {len(k)} 笔: WR {np.mean(k > 0)*100:.1f}%, avg_R {k.mean():+.4f}, total_R {k.sum():+.1f}")


if __name__ == "__main__":
    main()
