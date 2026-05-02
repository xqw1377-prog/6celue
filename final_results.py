from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics
import polars as pl

best_params = {
    'BTC': {'omega': [0.8, 4.0], 'edge': 0.004, 'vol_max': 0.7, 'atr': 25, 'trail': 0.25, 'max_rr': 3, 'cooldown': 10, 'confirm': 1},
    'ETH': {'omega': [1.2, 5.0], 'edge': 0.005, 'vol_max': 0.8, 'atr': 15, 'trail': 0.35, 'max_rr': 4, 'cooldown': 8, 'confirm': 1},
    'SOL': {'omega': [1.4, 8.0], 'edge': 0.008, 'vol_max': 0.9, 'atr': 12, 'trail': 0.3, 'max_rr': 3, 'cooldown': 8, 'confirm': 1},
    'BNB': {'omega': [1.4, 6.0], 'edge': 0.006, 'vol_max': 0.8, 'atr': 15, 'trail': 0.35, 'max_rr': 4, 'cooldown': 8, 'confirm': 1},
    'DOGE': {'omega': [1.4, 8.0], 'edge': 0.007, 'vol_max': 0.8, 'atr': 12, 'trail': 0.3, 'max_rr': 3, 'cooldown': 8, 'confirm': 1},
    'XRP': {'omega': [1.2, 6.0], 'edge': 0.005, 'vol_max': 0.8, 'atr': 12, 'trail': 0.3, 'max_rr': 3, 'cooldown': 8, 'confirm': 1},
}

coin_files = {
    'BTC': 'btc_futures_3m_4y.parquet',
    'ETH': 'eth_futures_3m_4y.parquet',
    'SOL': 'sol_futures_3m_4y.parquet',
    'BNB': 'bnb_futures_3m_4y.parquet',
    'DOGE': 'doge_futures_3m_4y.parquet',
    'XRP': 'xrp_futures_3m_4y.parquet',
}

print('='*80)
print('V5 策略最终优化结果 (含交易次数)')
print('目标: WR>=65%, Ann>=600%, DD<=20%, MaxCL<5')
print('='*80)

results = []
for coin, p in best_params.items():
    df = pl.read_parquet('data/' + coin_files[coin])
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    
    ol, oh = p['omega']
    eg, vm = p['edge'], p['vol_max']
    
    sig_r, sig_s = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'],
                      ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                      ind['c'], ol, oh, vm, eg, False)
    
    prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'],
               sig_r, sig_s, p['atr'], 60, p['trail'], p['max_rr'], 
               p['cooldown'], p['confirm'], 960, 0.0006)
    
    m = calc_metrics(prs, years, 0.05)
    
    n_trades = m['n_trades']
    n_yr = m['n_yr']
    wr = m['wr'] * 100
    ann = m['ann_pct']
    dd = m['dd_pct']
    cl = m['max_cl']
    rd = m['r_dd']
    
    if wr >= 65 and ann >= 600 and dd <= 20 and cl < 5:
        status = 'PASS'
    elif wr >= 60 and ann >= 500 and dd <= 20 and cl < 5:
        status = 'OK'
    elif wr >= 60 and dd <= 25 and cl <= 6:
        status = 'OK2'
    else:
        status = 'WARN'
    
    results.append({
        'coin': coin,
        'n_trades': n_trades,
        'n_yr': n_yr,
        'ann': ann, 'dd': dd, 'wr': wr, 'cl': cl, 'rd': rd,
        'status': status,
    })
    
    print(coin)
    print('  Signal: omega=[%s,%s] edge=%s vol_max=%s' % (ol, oh, eg, vm))
    print('  Exit:   atr=%s trail=%s max_rr=%s cd=%s cf=%s' % (p['atr'], p['trail'], p['max_rr'], p['cooldown'], p['confirm']))
    print('  Result: 年交易=%s 交易次数=%s 年化=%s%% 回撤=%s%% 胜率=%s%% 连亏=%s R/DD=%s [%s]' % (int(n_yr), n_trades, int(ann), int(dd), round(wr,1), cl, round(rd,1), status))
    print()

print('='*80)
print('汇总表格')
print('='*80)
print('币种 | 年交易 | 总次数 | 年化% | 回撤% | 胜率% | 连亏 | R/回撤 | 状态')
print('-'*80)

ann_list = []
dd_list = []
wr_list = []
cl_list = []
nyr_list = []

for r in sorted(results, key=lambda x: x['ann'], reverse=True):
    print(r['coin'] + '   | ' + str(int(r['n_yr'])).rjust(5) + ' | ' + str(r['n_trades']).rjust(6) + ' | ' + str(int(r['ann'])).rjust(5) + ' | ' + str(int(r['dd'])).rjust(4) + ' | ' + str(round(r['wr'],1)).rjust(6) + ' | ' + str(r['cl']).rjust(2) + ' | ' + str(round(r['rd'],1)).rjust(5) + ' | ' + r['status'])
    ann_list.append(r['ann'])
    dd_list.append(r['dd'])
    wr_list.append(r['wr'])
    cl_list.append(r['cl'])
    nyr_list.append(r['n_yr'])

print()
ann_avg = sum(ann_list) / 6
dd_avg = sum(dd_list) / 6
wr_avg = sum(wr_list) / 6
cl_avg = sum(cl_list) / 6
nyr_avg = sum(nyr_list) / 6

pass_count = sum(1 for r in results if r['status'] == 'PASS')
ok_count = sum(1 for r in results if r['status'] in ['PASS', 'OK'])
ok2_count = sum(1 for r in results if r['status'] in ['PASS', 'OK', 'OK2'])

print('平均  | ' + str(int(nyr_avg)).rjust(5) + ' |      | ' + str(int(ann_avg)).rjust(5) + ' | ' + str(int(dd_avg)).rjust(4) + ' | ' + str(round(wr_avg,1)).rjust(6) + ' | ' + str(round(cl_avg,1)).rjust(2) + ' |         | ')
print()
print('Portfolio指标:')
print('  年化收益: ' + str(int(ann_avg)) + '% (目标>=600%)')
print('  最大回撤: ' + str(int(dd_avg)) + '% (目标<=20%)')
print('  胜率: ' + str(round(wr_avg,1)) + '% (目标>=65%)')
print('  最大连亏: ' + str(round(cl_avg,1)) + ' (目标<5)')
print('  年均交易: ' + str(int(nyr_avg)))
print()
print('达标情况: PASS=%d, OK=%d, OK2=%d' % (pass_count, ok_count, ok2_count))