from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics
import polars as pl

coin_files = {'BTC': 'btc_futures_3m_4y.parquet', 'ETH': 'eth_futures_3m_4y.parquet', 'SOL': 'sol_futures_3m_4y.parquet'}

omega_cands = []
for ol in [1.5, 1.6, 1.8, 2.0, 2.2, 2.5, 3.0]:
    for oh in [5.0, 6.0, 8.0]:
        omega_cands.append((ol, oh))

edge_cands = [0.004, 0.005, 0.006]
vm_cands = [0.6, 0.7, 0.8]

exit_cands = []
for at in [15, 18, 20, 25]:
    for tr in [0.25, 0.3, 0.35]:
        for mr in [3, 4]:
            for cd in [8, 10, 15]:
                for cf in [0, 1]:
                    exit_cands.append((at, tr, mr, cd, cf))

print('Target: WR>=70%, PF>=2, CL<=3')
print('='*60)

results = {}
for coin in ['BTC', 'ETH', 'SOL']:
    df = pl.read_parquet('data/' + coin_files[coin])
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    
    best = None
    best_m = None
    
    for ol, oh in omega_cands:
        for eg in edge_cands:
            for vm in vm_cands:
                try:
                    sig_r, sig_s = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'],
                                      ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                                      ind['c'], ol, oh, vm, eg, False)
                    if len(sig_r) < 20:
                        continue
                    
                    for ep in exit_cands:
                        at, tr, mr, cd, cf = ep
                        try:
                            prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'],
                                       sig_r, sig_s, at, 60, tr, mr, cd, cf, 960, 0.0006)
                            if len(prs) < 20:
                                continue
                            
                            m = calc_metrics(prs, years, 0.05)
                            if not isinstance(m, dict):
                                continue
                            
                            wr = m['wr']
                            pf = m['pf']
                            cl = m['max_cl']
                            ann = m['ann_pct']
                            dd = m['dd_pct']
                            
                            # Strict: WR>=70%, PF>=2, CL<=3
                            if wr >= 0.70 and pf >= 2.0 and cl <= 3:
                                score = wr * pf / (cl + 1)
                                if best is None or score > best[0]:
                                    best = (score, ol, oh, eg, vm, at, tr, mr, cd, cf)
                                    best_m = m
                        except:
                            continue
                except:
                    continue
    
    # Relaxed if no strict
    if best is None:
        for ol, oh in omega_cands:
            for eg in edge_cands[:2]:
                for vm in vm_cands[:2]:
                    try:
                        sig_r, sig_s = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'],
                                          ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                                          ind['c'], ol, oh, vm, eg, False)
                        if len(sig_r) < 20:
                            continue
                        
                        for ep in exit_cands:
                            at, tr, mr, cd, cf = ep
                            try:
                                prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'],
                                           sig_r, sig_s, at, 60, tr, mr, cd, cf, 960, 0.0006)
                                if len(prs) < 20:
                                    continue
                                
                                m = calc_metrics(prs, years, 0.05)
                                if not isinstance(m, dict):
                                    continue
                                
                                wr = m['wr']
                                pf = m['pf']
                                cl = m['max_cl']
                                ann = m['ann_pct']
                                dd = m['dd_pct']
                                rd = m['r_dd']
                                
                                # Accept lower WR or PF if CL is low
                                if cl <= 3 and wr >= 0.65 and pf >= 1.5:
                                    score = wr * pf / (cl + 1)
                                    if best is None or score > best[0]:
                                        best = (score, ol, oh, eg, vm, at, tr, mr, cd, cf)
                                        best_m = m
                            except:
                                continue
                    except:
                        continue
    
    if best_m:
        wr = best_m['wr'] * 100
        pf = best_m['pf']
        cl = best_m['max_cl']
        ann = best_m['ann_pct']
        dd = best_m['dd_pct']
        rd = best_m['r_dd']
        n_yr = best_m['n_yr']
        
        cond = wr >= 70 and pf >= 2.0 and cl <= 3
        status = 'PASS' if cond else 'OK' if (cl <= 3 and wr >= 65 and pf >= 1.5) else 'WARN'
        
        results[coin] = {'wr': wr, 'pf': pf, 'cl': cl, 'ann': ann, 'dd': dd, 'rd': rd, 'n_yr': n_yr, 'status': status}
        
        print(coin + ' omega=[' + str(best[1]) + ',' + str(best[2]) + '] edge=' + str(best[3]) + ' vol_max=' + str(best[4]))
        print('  Exit: atr=' + str(best[5]) + ' trail=' + str(best[6]) + ' max_rr=' + str(best[7]) + ' cd=' + str(best[8]) + ' cf=' + str(best[9]))
        print('  n_yr=' + str(int(n_yr)) + ' ann=' + str(int(ann)) + '% dd=' + str(int(dd)) + '%')
        print('  wr=' + str(round(wr,1)) + '% pf=' + str(round(pf,1)) + ' cl=' + str(cl) + ' [' + status + ']')
        print()

print('Summary:')
print('Coin | n_yr | ann% | dd% | wr% | pf | cl | status')
print('-'*65)
for coin, r in sorted(results.items(), key=lambda x: x[1]['wr'], reverse=True):
    print(coin + ' | ' + str(int(r['n_yr'])).rjust(3) + ' | ' + str(int(r['ann'])).rjust(3) + ' | ' + str(int(r['dd'])).rjust(2) + ' | ' + str(round(r['wr'],1)).rjust(4) + ' | ' + str(round(r['pf'],1)).rjust(3) + ' | ' + str(r['cl']).rjust(1) + ' | ' + r['status'])