from engine.backtest import gen_signals, precompute, bt_v4, calc_metrics
import polars as pl

for coin in ['BTC', 'ETH', 'SOL']:
    df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
    ind = precompute(df)
    n_bars = len(df)
    years = n_bars / (365.25 * 24 * 20)
    
    print(f'\n=== {coin} ===')
    
    configs = [
        # 更激进的冷却+确认
        (1.6, 8.0, 0.006, 0, 12, 0.6, 4.0, 5, 2),
        (1.6, 8.0, 0.006, 0, 15, 0.8, 5.0, 8, 3),
        (1.6, 8.0, 0.006, 0, 18, 1.0, 6.0, 10, 3),
        # 收紧omega
        (2.0, 8.0, 0.005, 0, 15, 0.8, 5.0, 5, 2),
        (2.2, 8.0, 0.005, 0, 15, 0.8, 5.0, 5, 2),
        (2.5, 8.0, 0.004, 0, 18, 1.0, 6.0, 8, 3),
        # ADX filter
        (1.8, 8.0, 0.005, 30, 15, 0.8, 5.0, 5, 2),
        (2.0, 8.0, 0.005, 30, 18, 1.0, 5.0, 8, 3),
        # 组合
        (1.8, 7.0, 0.004, 0, 20, 1.0, 6.0, 10, 3),
    ]
    
    for ol, oh, edge, adx, atr, trail, max_rr, cd, cf in configs:
        r, s = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'],
            ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
            ind['c'], ind['adx'], ind['pdi'], ind['mdi'],
            ol, oh, 0.9, edge, True, adx > 0, adx)
        prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], r, s, 
                   atr, 60, trail, max_rr, cd, cf, 960, 0.0006)
        m = calc_metrics(prs, years, 0.05)
        print(f'ol={ol} oh={oh} cd={cd} cf={cf} atr={atr} trail={trail} adx={adx}')
        print(f'  年化={m["ann_pct"]} 胜率={m["wr"]*100:.1f} PF={m["pf"]} 连亏={m["max_cl"]}')