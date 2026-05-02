from engine.backtest import gen_signals, precompute, bt_v4, calc_metrics
import polars as pl

coin = 'BTC'
df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
ind = precompute(df)
n_bars = len(df)
years = n_bars / (365.25 * 24 * 20)

print('BTC 搜索...')
best = None
best_score = -999

configs = [
    (1.6, 8.0, 0.006, 0, 12, 0.6, 4.0, 3, 1),
    (1.8, 8.0, 0.006, 0, 12, 0.6, 4.0, 3, 1),
    (1.6, 8.0, 0.005, 0, 15, 0.6, 4.0, 3, 1),
    (1.8, 8.0, 0.005, 0, 15, 0.6, 4.0, 3, 1),
    (1.6, 8.0, 0.006, 25, 12, 0.6, 4.0, 3, 1),
    (1.8, 8.0, 0.006, 25, 12, 0.6, 4.0, 3, 1),
    (1.6, 8.0, 0.006, 25, 15, 0.6, 4.0, 3, 1),
    (1.8, 8.0, 0.006, 25, 15, 0.6, 4.0, 3, 1),
    (1.6, 8.0, 0.005, 25, 15, 0.8, 4.0, 3, 2),
    (1.8, 8.0, 0.005, 25, 15, 0.8, 4.0, 3, 2),
    (2.0, 8.0, 0.005, 25, 15, 0.8, 4.0, 3, 2),
    (1.6, 8.0, 0.004, 25, 18, 0.8, 5.0, 5, 2),
    (1.8, 8.0, 0.004, 25, 18, 0.8, 5.0, 5, 2),
    (2.0, 8.0, 0.004, 25, 18, 0.8, 5.0, 5, 2),
    (1.6, 7.0, 0.005, 0, 15, 0.6, 4.0, 3, 1),
    (1.8, 7.0, 0.005, 0, 15, 0.6, 4.0, 3, 1),
    (1.6, 6.0, 0.004, 0, 18, 0.8, 5.0, 5, 2),
    (1.8, 6.0, 0.004, 0, 18, 0.8, 5.0, 5, 2),
]

for ol, oh, edge, adx, atr, trail, max_rr, cd, cf in configs:
    r, s = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'],
        ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
        ind['c'], ind['adx'], ind['pdi'], ind['mdi'],
        ol, oh, 0.9, edge, True, adx > 0, adx)
    prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], r, s, 
               atr, 60, trail, max_rr, cd, cf, 960, 0.0006)
    m = calc_metrics(prs, years, 0.05)
    print(f'ol={ol} oh={oh} edge={edge} adx={adx} atr={atr} trail={trail} max_rr={max_rr} cd={cd} cf={cf}')
    print(f'  年化={m["ann_pct"]} 胜率={m["wr"]*100:.1f} PF={m["pf"]} 连亏={m["max_cl"]}')
    if m['max_cl'] <= 5 and m['ann_pct'] >= 450:
        score = m['ann_pct'] * m['wr'] / max(m['dd_pct'], 1)
        if score > best_score:
            best_score = score
            best = (ol, oh, edge, adx, atr, trail, max_rr, cd, cf, m)

print(f'\nBTC 最佳: {best[0:8]}')
if best:
    print(f'  结果: 年化={best[9]["ann_pct"]} 胜率={best[9]["wr"]*100:.1f} PF={best[9]["pf"]} 连亏={best[9]["max_cl"]}')