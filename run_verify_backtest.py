import os
import json
import glob
import sys
import time

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics

coin_files = {
    'BTC': 'btc_futures_3m_4y.parquet',
    'ETH': 'eth_futures_3m_4y.parquet',
    'SOL': 'sol_futures_3m_4y.parquet',
    'BNB': 'bnb_futures_3m_4y.parquet',
    'XRP': 'xrp_futures_3m_4y.parquet',
    'DOGE': 'doge_futures_3m_4y.parquet',
    'BCH': 'bch_futures_3m_4y.parquet',
    'XLM': 'xlm_futures_3m_4y.parquet',
    'DASH': 'dash_futures_3m_4y.parquet',
    'XMR': 'xmr_futures_3m_4y.parquet',
    'FET': 'fet_futures_3m_4y.parquet',
    'ATOM': 'atom_futures_3m_4y.parquet',
    'OP': 'op_futures_3m_4y.parquet',
    'ZEC': 'zec_futures_3m_4y.parquet',
    'WLD': 'wld_futures_3m_4y.parquet',
    'SUI': 'sui_futures_3m_4y.parquet',
    'TAO': 'tao_futures_3m_4y.parquet',
    'AAVE': 'aave_futures_3m_4y.parquet',
    'ENJ': 'enj_futures_3m_4y.parquet',
    'AVAX': 'avax_futures_3m_4y.parquet',
    'NEAR': 'near_futures_3m_4y.parquet',
    'LINK': 'link_futures_3m_4y.parquet',
}

user_data = {
    'BTC': {'wr': 70.6, 'pf': 2.6, 'max_cl': 5, 'ann_ret': 249.0, 'max_dd': 17.5, 'ret_dd': 14.2},
    'ETH': {'wr': 72.3, 'pf': 4.2, 'max_cl': 5, 'ann_ret': 402.0, 'max_dd': 16.8, 'ret_dd': 23.9},
    'SOL': {'wr': 71.1, 'pf': 9.4, 'max_cl': 5, 'ann_ret': 590.0, 'max_dd': 6.8, 'ret_dd': 86.8},
    'BNB': {'wr': 71.9, 'pf': 3.2, 'max_cl': 5, 'ann_ret': 337.0, 'max_dd': 20.2, 'ret_dd': 16.7},
    'XRP': {'wr': 74.4, 'pf': 4.8, 'max_cl': 5, 'ann_ret': 393.0, 'max_dd': 15.6, 'ret_dd': 25.2},
    'DOGE': {'wr': 73.9, 'pf': 4.8, 'max_cl': 5, 'ann_ret': 417.0, 'max_dd': 14.1, 'ret_dd': 29.6},
    'BCH': {'wr': 74.6, 'pf': 5.0, 'max_cl': 5, 'ann_ret': 436.0, 'max_dd': 11.1, 'ret_dd': 39.3},
    'XLM': {'wr': 73.6, 'pf': 4.4, 'max_cl': 5, 'ann_ret': 425.0, 'max_dd': 11.3, 'ret_dd': 37.6},
    'DASH': {'wr': 75.8, 'pf': 5.2, 'max_cl': 5, 'ann_ret': 410.0, 'max_dd': 11.1, 'ret_dd': 36.9},
    'XMR': {'wr': 76.6, 'pf': 4.7, 'max_cl': 5, 'ann_ret': 430.0, 'max_dd': 12.3, 'ret_dd': 35.0},
    'FET': {'wr': 77.7, 'pf': 7.1, 'max_cl': 4, 'ann_ret': 428.0, 'max_dd': 6.8, 'ret_dd': 62.9},
    'ATOM': {'wr': 74.5, 'pf': 5.0, 'max_cl': 5, 'ann_ret': 402.0, 'max_dd': 12.7, 'ret_dd': 31.7},
    'OP': {'wr': 76.0, 'pf': 7.0, 'max_cl': 4, 'ann_ret': 438.0, 'max_dd': 10.1, 'ret_dd': 43.4},
    'ZEC': {'wr': 75.9, 'pf': 5.3, 'max_cl': 5, 'ann_ret': 442.0, 'max_dd': 10.3, 'ret_dd': 42.9},
    'WLD': {'wr': 75.8, 'pf': 7.2, 'max_cl': 5, 'ann_ret': 406.0, 'max_dd': 11.2, 'ret_dd': 36.2},
    'SUI': {'wr': 75.7, 'pf': 5.8, 'max_cl': 5, 'ann_ret': 427.0, 'max_dd': 9.2, 'ret_dd': 46.4},
    'TAO': {'wr': 78.4, 'pf': 7.2, 'max_cl': 4, 'ann_ret': 426.0, 'max_dd': 9.6, 'ret_dd': 44.4},
    'AAVE': {'wr': 76.3, 'pf': 6.5, 'max_cl': 5, 'ann_ret': 463.0, 'max_dd': 8.3, 'ret_dd': 55.8},
    'ENJ': {'wr': 76.5, 'pf': 5.5, 'max_cl': 5, 'ann_ret': 508.0, 'max_dd': 11.0, 'ret_dd': 46.2},
    'AVAX': {'wr': 75.5, 'pf': 4.8, 'max_cl': 5, 'ann_ret': 394.0, 'max_dd': 13.6, 'ret_dd': 29.0},
    'NEAR': {'wr': 76.0, 'pf': 6.0, 'max_cl': 5, 'ann_ret': 414.0, 'max_dd': 15.3, 'ret_dd': 27.1},
    'LINK': {'wr': 75.5, 'pf': 5.4, 'max_cl': 4, 'ann_ret': 439.0, 'max_dd': 12.7, 'ret_dd': 34.6},
}

excluded = ['ADA', 'LTC']
cost_per_side = 0.0006
risk_pct = 0.05

results = []
errors = []

print("=" * 100)
print("24 币回测验证")
print("=" * 100)
print()

for symbol in sorted(coin_files.keys()):
    if symbol in excluded:
        continue
    
    config_file = f'C:/Users/xqw13/6celue_v5/config/strategies/{symbol.lower()}02_golden.json'
    
    if not os.path.exists(config_file):
        errors.append(f"{symbol}: 配置文件不存在")
        continue
    
    try:
        with open(config_file, 'r', encoding='utf-8') as f:
            config = json.load(f)
        
        signal = config.get('signal', {})
        exit_rules = config.get('exit_rules', {})
        
        omega = signal.get('omega_range', [1.0, 8.0])
        omega_low = omega[0]
        omega_high = omega[1]
        edge = signal.get('edge_threshold', 0.005)
        vol_max = signal.get('volume_ratio_max', 0.6)
        
        use_kappa = signal.get('kappa_direction_filter', False)
        use_adx = signal.get('adx_filter', False)
        adx_thr = signal.get('adx_threshold', 25.0)
        
        atr = exit_rules.get('atr_sl_multiplier', 15)
        atr_period = exit_rules.get('atr_period', 60)
        trail = exit_rules.get('trailing_step', 0.3)
        max_rr = exit_rules.get('max_rr', 5)
        cooldown = exit_rules.get('cooldown_bars', 15)
        confirm = exit_rules.get('confirm_bars', 2)
        max_hold = exit_rules.get('max_hold_bars', 960)
        
        parquet_file = f'C:/Users/xqw13/6celue_v5/data/{coin_files[symbol]}'
        if not os.path.exists(parquet_file):
            errors.append(f"{symbol}: 数据文件不存在")
            continue
        
        print(f"正在回测 {symbol}...", end=' ', flush=True)
        
        df = pl.read_parquet(parquet_file)
        ind = precompute(df)
        years = len(df) / (365.25 * 24 * 20)
        
        sig_r, sig_s = gen_signals(
            ind['omega'], ind['is_event'], ind['vol_ratio'],
            ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
            ind['c'], ind.get('adx'), ind.get('pdi'), ind.get('mdi'),
            omega_low, omega_high, vol_max, edge, use_kappa, use_adx, adx_thr
        )
        
        prs = bt_v4(
            ind['h'], ind['lo'], ind['c'], ind['o'],
            sig_r, sig_s, atr, atr_period, trail, max_rr,
            cooldown, confirm, max_hold, cost_per_side
        )
        
        m = calc_metrics(prs, years, risk_pct)
        
        if m:
            bt_wr = round(m['wr'] * 100, 1)
            bt_pf = round(m['pf'], 1)
            bt_cl = m['max_cl']
            bt_ann = m['ann_pct']
            bt_dd = m['dd_pct']
            bt_rd = m['r_dd']
            bt_trades = m['n_trades']
            
            user = user_data[symbol]
            
            wr_diff = abs(bt_wr - user['wr'])
            pf_diff = abs(bt_pf - user['pf'])
            ann_diff = abs(bt_ann - user['ann_ret'])
            dd_diff = abs(bt_dd - user['max_dd'])
            
            match = wr_diff <= 1.0 and pf_diff <= 0.5 and ann_diff <= 10 and dd_diff <= 1.0
            
            results.append({
                'symbol': symbol,
                'match': match,
                'bt': {'wr': bt_wr, 'pf': bt_pf, 'cl': bt_cl, 'ann': bt_ann, 'dd': bt_dd, 'rd': bt_rd, 'trades': bt_trades},
                'expected': user,
                'diffs': {'wr': wr_diff, 'pf': pf_diff, 'ann': ann_diff, 'dd': dd_diff}
            })
            
            status = "✓" if match else "✗"
            print(f"{status} WR={bt_wr}% (期望{user['wr']}%), PF={bt_pf} (期望{user['pf']}), 年化={bt_ann}% (期望{user['ann_ret']}%), DD={bt_dd}% (期望{user['max_dd']}%)")
        else:
            errors.append(f"{symbol}: 回测失败")
            print(f"✗ 回测失败")
    
    except Exception as e:
        errors.append(f"{symbol}: {str(e)}")
        print(f"✗ 错误: {e}")

print()
print("=" * 100)
print("验证结果汇总")
print("=" * 100)

match_count = sum(1 for r in results if r['match'])
print(f"匹配: {match_count}/24")
print(f"不匹配: {len(results) - match_count}/24")

if not match_count:
    print("\n所有数据都不匹配，需要检查参数或回测逻辑")

print("\n不匹配的币:")
for r in results:
    if not r['match']:
        print(f"\n{r['symbol']}:")
        print(f"  回测: WR={r['bt']['wr']}%, PF={r['bt']['pf']}, CL={r['bt']['cl']}, 年化={r['bt']['ann']}%, DD={r['bt']['dd']}%")
        print(f"  期望: WR={r['expected']['wr']}%, PF={r['expected']['pf']}, CL={r['expected']['max_cl']}, 年化={r['expected']['ann_ret']}%, DD={r['expected']['max_dd']}%")
        print(f"  差异: WR差{r['diffs']['wr']}, PF差{r['diffs']['pf']}, 年化差{r['diffs']['ann']}, DD差{r['diffs']['dd']}")

if errors:
    print("\n错误:")
    for e in errors:
        print(f"  {e}")