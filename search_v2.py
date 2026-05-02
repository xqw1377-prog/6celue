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
    
    # 更大范围搜索
    for ol in [1.5, 1.6, 1.7, 1.8, 1.9, 2.0, 2.1, 2.2]:
        for oh in [6.0, 7.0, 8.0, 9.0]:
            if ol >= oh:
                continue
            for edge in [0.004, 0.005, 0.006]:
                for adx_th in [0, 20, 25, 30]:
                    for atr in [10, 12, 15, 18]:
                        for trail in [0.5, 0.6, 0.7, 0.8]:
                            for max_rr in [3.5, 4.0, 4.5, 5.0]:
                                for cf in [1, 2, 3]:
                                    for cd in [3, 5, 8]:
                                        r, s = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'],
                                            ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                                            ind['c'], ind['adx'], ind['pdi'], ind['mdi'],
                                            ol, oh, 0.9, edge, True, adx_th > 0, adx_th)
                                        if len(r) < 30:
                                            continue
                                        prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], r, s, 
                                                   atr, 60, trail, max_rr, cd, cf, 960, 0.0006)
                                        m = calc_metrics(prs, years, 0.05)
                                        
                                        # 优先保证年化不太低, 连亏<=5
                                        if m['max_cl'] <= 5 and m['ann_pct'] >= 400:
                                            score = m['ann_pct'] * m['wr'] * m['pf'] / max(m['dd_pct'], 1)
                                            if score > best_score:
                                                best_score = score
                                                best = (ol, oh, edge, adx_th, atr, trail, max_rr, cf, cd, m)
    
    results[coin] = best

print('\n=== 汇总 ===')
for coin, r in results.items():
    if r:
        print(f'{coin}:')
        print(f'  参数: ol={r[0]} oh={r[1]} edge={r[2]} adx={r[3]} atr={r[4]} trail={r[5]} max_rr={r[6]} cf={r[7]} cd={r[8]}')
        print(f'  结果: 年化={r[9]["ann_pct"]} 回撤={r[9]["dd_pct"]} 胜率={r[9]["wr"]*100:.1f}% PF={r[9]["pf"]:.1f} 连亏={r[9]["max_cl"]}')
    else:
        print(f'{coin}: 无满足条件的结果')

print(f'\n耗时: {time.time()-t0:.1f}s')