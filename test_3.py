from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics
import polars as pl

coins = {'BTC': 'btc_futures_3m_4y.parquet', 'ETH': 'eth_futures_3m_4y.parquet', 'SOL': 'sol_futures_3m_4y.parquet'}

sig = [([2.0, 6.0], 0.005, 0.7), ([2.5, 8.0], 0.006, 0.7)]
ex = [(20, 0.25, 3, 10, 1), (25, 0.25, 3, 10, 1)]

for coin in ['BTC', 'ETH', 'SOL']:
    df = pl.read_parquet('data/' + coins[coin])
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    
    best = None
    best_m = None
    
    for sp in sig:
        ol, oh = sp[0]
        eg, vm = sp[1], sp[2]
        
        sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'],
                          ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                          ind['c'], ol, oh, vm, eg, False)
        
        for ep in ex:
            prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, ep[0], 60, ep[1], ep[2], ep[3], ep[4], 960, 0.0006)
            
            if len(prs) >= 20:
                m = calc_metrics(prs, years, 0.05)
                
                if m['max_cl'] <= 3:
                    score = m['wr'] * m['pf'] / (m['max_cl'] + 1)
                    if best is None or score > best:
                        best = score
                        best_m = m
    
    if best_m:
        wr = best_m['wr'] * 100
        pf = best_m['pf']
        cl = best_m['max_cl']
        ann = best_m['ann_pct']
        dd = best_m['dd_pct']
        n_yr = best_m['n_yr']
        
        status = 'PASS' if (wr >= 70 and pf >= 2.0 and cl <= 3) else 'OK'
        
        print(coin + ' n_yr=' + str(int(n_yr)) + ' ann=' + str(int(ann)) + '% dd=' + str(int(dd)) + '% wr=' + str(round(wr,1)) + '% pf=' + str(round(pf,1)) + ' cl=' + str(cl) + ' [' + status + ']')