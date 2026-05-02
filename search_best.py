from engine.backtest import gen_signals, precompute, bt_v4, calc_metrics
import polars as pl
import time

t0 = time.time()
results = {}

for coin in ['BTC', 'ETH', 'SOL']:
    print(f'\n=== {coin} ===')
    df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
    ind = precompute(df)
    n_bars = len(df)
    years = n_bars / (365.25 * 24 * 20)
    
    best = None
    best_score = -999
    
    # 小范围搜索
    for ol in [1.6, 1.8, 2.0]:
        for edge in [0.005, 0.006]:
            for adx_th in [0, 25, 30]:
                for atr in [12, 15]:
                    for trail in [0.6, 0.8]:
                        for cf in [1, 2]:
                            for cd in [3, 5]:
                                r, s = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'],
                                    ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                                    ind['c'], ind['adx'], ind['pdi'], ind['mdi'],
                                    ol, 8.0, 0.9, edge, True, adx_th > 0, adx_th)
                                if len(r) < 30:
                                    continue
                                prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], r, s, 
                                           atr, 60, trail, 4.0, cd, cf, 960, 0.0006)
                                m = calc_metrics(prs, years, 0.05)
                                
                                # 目标: 胜率不下降, 年化不下降, 连亏<=5
                                if m['wr'] >= 0.52 and m['ann_pct'] >= 450 and m['max_cl'] <= 5:
                                    score = m['ann_pct'] * m['wr'] * m['pf'] / max(m['dd_pct'], 1)
                                    if score > best_score:
                                        best_score = score
                                        best = (ol, edge, adx_th, atr, trail, cf, cd, m)
                                        print(f'  找到: ol={ol} edge={edge} adx={adx_th} atr={atr} trail={trail} cf={cf} cd={cd}')
                                        print(f'    年化={m["ann_pct"]} 胜率={m["wr"]*100:.1f} PF={m["pf"]:.1f} 连亏={m["max_cl"]}')
    
    results[coin] = best

print('\n=== 汇总 ===')
for coin, r in results.items():
    if r:
        print(f'{coin}: ol={r[0]} edge={r[1]} adx={r[2]} atr={r[3]} trail={r[4]} cf={r[5]} cd={r[6]}')
        print(f'  年化={r[7]["ann_pct"]} 胜率={r[7]["wr"]*100:.1f} PF={r[7]["pf"]:.1f} 连亏={r[7]["max_cl"]}')
    else:
        print(f'{coin}: 无满足条件的结果')

print(f'\n耗时: {time.time()-t0:.1f}s')