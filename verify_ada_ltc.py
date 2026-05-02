#!/usr/bin/env python3
"""验证 ADA LTC 策略"""
import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics
from pathlib import Path

def verify_coin(coin: str):
    df = pl.read_parquet(f"data/{coin.lower()}_futures_3m_4y.parquet")
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    cfg = Path(f"config/strategies/{coin.lower()}02_golden.json")
    if not cfg.exists():
        print(f"{coin}: Config not found")
        return

    import json
    with open(cfg, encoding='utf-8') as f:
        config = json.load(f)

    sig = config.get("signal", {})
    ext = config.get("exit_rules", {})

    omega_lo = sig.get("omega_range", [1.0, 8.0])[0]
    omega_hi = sig.get("omega_range", [1.0, 8.0])[1]
    edge = sig.get("edge_threshold", 0.005)
    vol_max = sig.get("volume_ratio_max", 0.6)

    atr_sl = ext.get("atr_sl_multiplier", 18.0)
    trail = ext.get("trailing_step", 0.2)
    max_rr = ext.get("max_rr", 6.0)
    cooldown = ext.get("cooldown_bars", 20)
    confirm = ext.get("confirm_bars", 3)
    max_hold = ext.get("max_hold_bars", 960)

    sr, ss = gen_signals(
        ind["omega"], ind["is_event"], ind["vol_ratio"],
        ind["h_max_4h"], ind["l_min_4h"], ind["kappa_mom5"],
        ind["c"], ind["adx"], ind["pdi"], ind["mdi"],
        omega_lo, omega_hi, vol_max, edge, False, False, 25.0,
    )

    prs = bt_v4(
        ind["h"], ind["lo"], ind["c"], ind["o"],
        sr, ss, atr_sl, 60, trail, max_rr,
        cooldown, confirm, max_hold, 0.0006,
    )

    m = calc_metrics(prs, years, 0.05)
    print(f"{coin}:")
    print(f"  WR: {m['wr']*100:.1f}% (配置期望: {config['backtest_metrics_rmultiple']['win_rate']*100:.1f}%)")
    print(f"  PF: {m['pf']:.2f} (配置期望: {config['backtest_metrics_rmultiple']['profit_factor']:.1f})")
    print(f"  CL: {m['max_cl']}")
    print(f"  DD: {m['dd_pct']:.1f}%")
    print(f"  n_yr: {m['n_yr']:.0f}")
    print(f"  ann: {m['ann_pct']:.0f}%")
    print(f"  交易数: {len(prs)}")
    print()

verify_coin("ADA")
verify_coin("LTC")