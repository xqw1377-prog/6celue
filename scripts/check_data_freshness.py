import pathlib, time
import polars as pl

root = pathlib.Path("data")
coins = ["btc","eth","sol","xrp","ltc","doge","ada","link","sui","aave","xmr","ordi","hype","ena","fet"]
for c in coins:
    p = root / f"{c}_futures_3m_4y.parquet"
    if not p.exists():
        print(f"{c.upper():<6}  MISSING")
        continue
    df = pl.read_parquet(p, columns=["timestamp"])
    last_ms = int(df["timestamp"].max())
    print(f"{c.upper():<6}  rows={df.height:>8}  last={time.strftime('%Y-%m-%d %H:%M', time.localtime(last_ms/1000))}")
