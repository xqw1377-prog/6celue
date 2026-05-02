#!/usr/bin/env python3
"""Capture live feed snapshot - simplified version."""

import sys
from pathlib import Path

ROOT = Path("C:/Users/xqw13/6celue_v5")
sys.path.insert(0, str(ROOT))

import polars as pl


def main():
    coin = "BTC"
    path = ROOT / f"data/{coin.lower()}_futures_3m_4y.parquet"
    
    if not path.exists():
        print(f"[SKIP] No data: {path}")
        return
    
    df = pl.read_parquet(path)
    last_n = 100
    df_tail = df.tail(last_n)
    
    print(f"[OK] {coin}: {len(df_tail)} bars, last close = {df_tail['close'][-1]}")
    
    # Try precompute
    from engine.backtest import precompute
    ind = precompute(df_tail)
    
    print(f"  omega: {ind['omega'][-5:].tolist()}")
    print(f"  atr: {ind['atr'][-5:].tolist()}")


if __name__ == "__main__":
    main()