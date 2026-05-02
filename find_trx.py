from engine.backtest import gen_signals, precompute, bt_v4, calc_metrics
import polars as pl

coin = 'TRX'
df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
ind = precompute(df)
years = len(df) / (365.25 * 24 * 20)

print(f'=== {coin} 尝试 ===')

# 只看指标
configs = [
    (1.0, 0.005, 20, 3),
    (1.2, 0.005, 20, 3),
    (1.0, 0.006, 20, 3),
    (1.2, 0.006, 20, 3),
    (0.8, 0.005, 15, 3),
    (0.8, 0.006, 15, 3),
    (1.4, 0.005, 25, 3),
    (1.4, 0.006, 25, 3),
]

for ol, edge, cd, cf in configs:
    r, s = gen_signals(
        ind['omega'], ind['is_event'], ind['vol_ratio'],
        ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
        ind['c'], ind['adx'], ind['pdi'], ind['mdi'],
        ol, 8.0, 0.6, edge, False, False, 0)
    if len(r) < 20:
        continue
    prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], r, s, 
               18, 60, 0.2, 6.0, cd, cf, 960, 0.0006)
    if len(prs) == 0:
        continue
    m = calc_metrics(prs, years, 0.05)
    print(f'ol={ol} edge={edge} cd={cd} cf={cf} => WR={m["wr"]*100:.1f}% CL={m["max_cl"]} PF={m["pf"]:.1f} DD={m["dd_pct"]:.1f}%')