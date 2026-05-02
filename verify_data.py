import os
import json
import glob
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

user_data = {
    'BTC': {'wr': 70.6, 'pf': 2.6, 'max_cl': 5, 'ann_ret': 249.0, 'max_dd': 17.5, 'ret_dd': 14.2},
    'ETH': {'wr': 72.3, 'pf': 4.2, 'max_cl': 5, 'ann_ret': 402.0, 'max_dd': 16.8, 'ret_dd': 23.9},
    'SOL': {'wr': 71.08, 'pf': 9.29, 'max_cl': 5, 'ann_ret': 772.0, 'max_dd': 10.8, 'ret_dd': 71.5},
    'BNB': {'wr': 71.9, 'pf': 3.2, 'max_cl': 5, 'ann_ret': 337.0, 'max_dd': 20.2, 'ret_dd': 16.7},
    'XRP': {'wr': 74.4, 'pf': 4.8, 'max_cl': 5, 'ann_ret': 393.0, 'max_dd': 15.6, 'ret_dd': 25.2},
    'DOGE': {'wr': 73.9, 'pf': 4.8, 'max_cl': 5, 'ann_ret': 417.0, 'max_dd': 14.1, 'ret_dd': 29.6},
    'BCH': {'wr': 74.6, 'pf': 5.0, 'max_cl': 5, 'ann_ret': 436.0, 'max_dd': 11.1, 'ret_dd': 39.3},
    'XLM': {'wr': 73.6, 'pf': 4.4, 'max_cl': 5, 'ann_ret': 418.0, 'max_dd': 11.7, 'ret_dd': 35.7},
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

strategy_dir = 'C:/Users/xqw13/6celue_v5/config/strategies'
preferred_files = glob.glob(f'{strategy_dir}/*02_golden.json')
strategy_files = [
    f for f in sorted(preferred_files)
    if not os.path.basename(f).endswith('_02_golden.json')
]

mismatches = []
matches = []
missing_files = []

for f in strategy_files:
    filename = os.path.basename(f)
    symbol = filename.replace('02_golden.json', '').upper()
    
    if symbol in excluded:
        continue
    
    if symbol not in user_data:
        missing_files.append(symbol)
        continue
    
    try:
        with open(f, 'r', encoding='utf-8', errors='replace') as fp:
            data = json.load(fp)
        
        metrics = data.get('backtest_metrics_rmultiple', {})
        risk_table = metrics.get('risk_scaling_table', {})
        risk_5pct = risk_table.get('risk_5pct', {})
        
        config_wr = round(metrics.get('win_rate', 0) * 100, 1)
        config_pf = metrics.get('profit_factor', 0)
        config_cl = metrics.get('max_consec_loss', 0)
        config_ann = risk_5pct.get('ann_ret_pct', 0)
        config_dd = risk_5pct.get('max_dd_pct', 0)
        config_rd = risk_5pct.get('ret_dd', 0)
        
        user = user_data[symbol]
        
        wr_diff = abs(config_wr - user['wr'])
        pf_diff = abs(config_pf - user['pf'])
        ann_diff = abs(config_ann - user['ann_ret'])
        dd_diff = abs(config_dd - user['max_dd'])
        rd_diff = abs(config_rd - user['ret_dd'])
        
        if wr_diff > 0.5 or pf_diff > 0.2 or ann_diff > 5 or dd_diff > 0.5 or rd_diff > 1:
            mismatches.append({
                'symbol': symbol,
                'config': {'wr': config_wr, 'pf': config_pf, 'cl': config_cl, 'ann': config_ann, 'dd': config_dd, 'rd': config_rd},
                'user': user,
                'diffs': {'wr': wr_diff, 'pf': pf_diff, 'ann': ann_diff, 'dd': dd_diff, 'rd': rd_diff}
            })
        else:
            matches.append(symbol)
    
    except Exception as e:
        print(f"Error reading {f}: {e}")

print("=" * 80)
print("24 币配置文件数据核对")
print("=" * 80)
print(f"\n匹配: {len(matches)}个")
print(f"不匹配: {len(mismatches)}个")
print(f"缺失: {len(missing_files)}个")

if mismatches:
    print("\n" + "=" * 80)
    print("数据不匹配的币:")
    print("=" * 80)
    for m in mismatches:
        print(f"\n{m['symbol']}:")
        print(f"  配置: WR={m['config']['wr']}%, PF={m['config']['pf']}, CL={m['config']['cl']}, 年化={m['config']['ann']}%, DD={m['config']['dd']}%, R/D={m['config']['rd']}")
        print(f"  用户: WR={m['user']['wr']}%, PF={m['user']['pf']}, CL={m['user']['max_cl']}, 年化={m['user']['ann_ret']}%, DD={m['user']['max_dd']}%, R/D={m['user']['ret_dd']}")
        print(f"  差异: WR={m['diffs']['wr']}, PF={m['diffs']['pf']}, 年化={m['diffs']['ann']}, DD={m['diffs']['dd']}, R/D={m['diffs']['rd']}")

print("\n" + "=" * 80)
print("匹配的币:")
print("=" * 80)
print(matches)