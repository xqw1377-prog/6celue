"""Compare ATR-based SL distance vs ZERO_LIQUIDATION cap for each coin's config.

If ATR SL > ZERO_LIQUIDATION cap (1.2% for 50x lev), ZERO_LIQUIDATION fires first
on every losing trade -> live dies, offline thrives.
"""
import json
from pathlib import Path

import polars as pl  # type: ignore

ROOT = Path(__file__).resolve().parent.parent
LEVERAGE = 50
MAX_LOSS_PCT = LEVERAGE * 0.012 if LEVERAGE > 40 else LEVERAGE * 0.01
ZERO_LIQ_PCT = MAX_LOSS_PCT / LEVERAGE * 100.0  # in percent of entry price

print(f"Leverage = {LEVERAGE}x")
print(f"ZERO_LIQUIDATION fires at |price_move| >= {ZERO_LIQ_PCT:.3f}% of entry price\n")

# Coin/config/parquet mapping (subset of the 14 live coins)
COIN_MAP = {
    "SUI":  ("sui02_golden.json",  "sui_futures_3m_4y.parquet"),
    "XMR":  ("xmr02_golden.json",  "xmr_futures_3m_4y.parquet"),
    "LINK": ("link02_golden.json", "link_futures_3m_4y.parquet"),
    "AAVE": ("aave02_golden.json", "aave_futures_3m_4y.parquet"),
    "HYPE": ("hype02_golden.json", "hype_futures_3m_4y.parquet"),
    "XRP":  ("xrp02_golden.json",  "xrp_futures_3m_4y.parquet"),
    "ETH":  ("eth02_golden.json",  "eth_futures_3m_4y.parquet"),
    "SOL":  ("sol02_golden.json",  "sol_futures_3m_4y.parquet"),
}

print(f"{'coin':<6} {'atr_sl_mult':>11} {'atr_period':>10} "
      f"{'avg_atr_pct':>11} {'atr_sl_pct':>11} {'atr>ZeroLiq?':>14}")
print("-" * 76)
for coin, (cfg_name, parquet_name) in COIN_MAP.items():
    cfg_path = ROOT / "config" / "strategies" / cfg_name
    data_path = ROOT / "data" / parquet_name
    if not cfg_path.exists() or not data_path.exists():
        continue
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    ex = cfg["exit_rules"]
    atr_mult = float(ex["atr_sl_multiplier"])
    atr_period = int(ex["atr_period"])

    df = pl.read_parquet(data_path).tail(atr_period * 3000)
    # Use last ~9000 bars ~= 9 days if 3m for stable estimate
    tail = df.tail(10000).to_pandas()
    highs = tail["high"].values
    lows = tail["low"].values
    closes = tail["close"].values

    import numpy as np
    tr = np.maximum(highs - lows,
                    np.maximum(np.abs(highs - np.roll(closes, 1)),
                               np.abs(lows - np.roll(closes, 1))))
    # simple rolling mean
    n = atr_period
    atr = np.convolve(tr, np.ones(n) / n, mode="valid")
    avg_atr = float(atr.mean())
    avg_close = float(closes[-len(atr):].mean())
    atr_pct = avg_atr / avg_close * 100.0
    atr_sl_pct = atr_pct * atr_mult

    flag = ">>" if atr_sl_pct > ZERO_LIQ_PCT else "ok"
    print(f"{coin:<6} {atr_mult:>11.2f} {atr_period:>10d} "
          f"{atr_pct:>10.3f}% {atr_sl_pct:>10.3f}% {flag:>14}")
