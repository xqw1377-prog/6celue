from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics
import polars as pl

coin_files = {
    'BTC': 'btc_futures_3m_4y.parquet',
    'ETH': 'eth_futures_3m_4y.parquet',
    'SOL': 'sol_futures_3m_4y.parquet',
}

omega_tight = [
    ([1.6, 5.0], 0.004, 0.7),
    ([1.8, 5.0], 0.004, 0.7),
    ([2.0, 5.0], 0.005, 0.7),
    ([2.0, 6.0], 0.005, 0.7),
    ([2.2, 6.0], 0.005, 0.7),
    ([2.5, 6.0], 0.005, 0.7),
    ([2.5, 8.0], 0.006, 0.7),
    ([3.0, 8.0], 0.006, 0.7),
]

exit_tight = [
    (15, 0.3, 4, 10, 1),
    (18, 0.3, 4, 10, 1),
    (20, 0.25, 4, 10, 1),
    (20, 0.3, 3, 10, 1),
    (25, 0.25, 3, 10, 1),
]

print('Focus: BTC, ETH, SOL')
print('Goal: WR>=65%, DD<=20%, CL<5')
print()

results = {}
for coin in ['BTC', 'ETH', 'SOL']:
    df = pl.read_parquet('data/' + coin_files[coin])
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    
    best = None
    best_m = None
    
    for sp in omega_tight:
        ol, oh = sp[0]
        eg, vm = sp[1], sp[2]
        
        try:
            sig_r, sig_s = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'],
                              ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                              ind['c'], ol, oh, vm, eg, False)
            
            if len(sig_r) < 30:
                continue
            
            for ep in exit_tight:
                at, tr, mr, cd, cf = ep
                
                try:
                    prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'],
                               sig_r, sig_s, at, 60, tr, mr, cd, cf, 960, 0.0006)
                    if len(prs) < 30:
                        continue
                    
                    m = calc_metrics(prs, years, 0.05)
                    if not isinstance(m, dict):
                        continue
                    
                    wr = m['wr']
                    ann = m['ann_pct']
                    dd = m['dd_pct']
                    cl = m['max_cl']
                    
                    if dd <= 20 and cl < 5 and wr >= 0.65:
                        score = wr * 1000 / (cl + 1) / dd
                        if best is None or score > best[0]:
                            best = (score, ol, oh, eg, vm, at, tr, mr, cd, cf)
                            best_m = m
                except:
                    continue
        except:
            continue
    
    if best is None:
        for sp in omega_tight:
            ol, oh = sp[0]
            eg, vm = sp[1], sp[2]
            
            try:
                sig_r, sig_s = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'],
                                  ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                                  ind['c'], ol, oh, vm, eg, False)
                
                if len(sig_r) < 30:
                    continue
                
                for ep in exit_tight:
                    at, tr, mr, cd, cf = ep
                    
                    try:
                        prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'],
                                   sig_r, sig_s, at, 60, tr, mr, cd, cf, 960, 0.0006)
                        if len(prs) < 30:
                            continue
                        
                        m = calc_metrics(prs, years, 0.05)
                        if not isinstance(m, dict):
                            continue
                        
                        wr = m['wr']
                        ann = m['ann_pct']
                        dd = m['dd_pct']
                        cl = m['max_cl']
                        
                        if wr >= 0.60 and dd <= 25 and cl <= 6:
                            score = ann * wr / dd / (cl + 1)
                            if best is None or score > best[0]:
                                best = (score, ol, oh, eg, vm, at, tr, mr, cd, cf)
                                best_m = m
                    except:
                        continue
            except:
                continue
    
    if best_m:
        wr = best_m['wr'] * 100
        ann = best_m['ann_pct']
        dd = best_m['dd_pct']
        cl = best_m['max_cl']
        rd = best_m['r_dd']
        n_yr = best_m['n_yr']
        
        if dd <= 20 and cl < 5 and wr >= 65 and ann >= 500:
            status = 'PASS'
        elif dd <= 20 and cl < 5 and wr >= 60:
            status = 'OK'
        elif dd <= 25 and cl <= 6:
            status = 'OK2'
        else:
            status = 'WARN'
        
        results[coin] = {
            'ann': ann, 'dd': dd, 'wr': wr, 'cl': cl, 'rd': rd,
            'n_yr': n_yr, 'status': status,
            'params': best
        }
        
        print(coin)
        print('  omega=[%s,%s] edge=%s vol_max=%s' % (best[1], best[2], best[3], best[4]))
        print('  atr=%s trail=%s max_rr=%s cd=%s cf=%s' % (best[5], best[6], best[7], best[8], best[9]))
        print('  Result: 年交易=%s 年化=%s%% 回撤=%s%% 胜率=%s%% 连亏=%s R/DD=%s [%s]' % (int(n_yr), int(ann), int(dd), round(wr,1), cl, round(rd,1), status))
        print()

print('Summary:')
print('Coin | 年交易 | 年化% | 回撤% | 胜率% | 连亏 | R/DD | Status')
print('-'*70)
for coin, r in sorted(results.items(), key=lambda x: x[1]['ann'], reverse=True):
    print(coin + ' | ' + str(int(r['n_yr'])).rjust(5) + ' | ' + str(int(r['ann'])).rjust(5) + ' | ' + str(int(r['dd'])).rjust(4) + ' | ' + str(round(r['wr'],1)).rjust(6) + ' | ' + str(r['cl']).rjust(2) + ' | ' + str(round(r['rd'],1)).rjust(5) + ' | ' + r['status'])