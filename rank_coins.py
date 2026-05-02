import os
import json
import glob
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')

data = [
    {'symbol': 'BTC', 'wr': 70.6, 'pf': 7.58, 'max_cl': 5, 'ann_ret': 249.0, 'max_dd': 6.3, 'ret_dd': 39.5},
    {'symbol': 'ETH', 'wr': 76.4, 'pf': 4.34, 'max_cl': 3, 'ann_ret': 348.0, 'max_dd': 8.4, 'ret_dd': 41.4},
    {'symbol': 'SOL', 'wr': 77.3, 'pf': 9.61, 'max_cl': 3, 'ann_ret': 590.0, 'max_dd': 5.2, 'ret_dd': 113.5},
    {'symbol': 'BNB', 'wr': 74.9, 'pf': 4.32, 'max_cl': 4, 'ann_ret': 127.0, 'max_dd': 10.0, 'ret_dd': 12.7},
    {'symbol': 'XRP', 'wr': 74.4, 'pf': 4.8, 'max_cl': 5, 'ann_ret': 393.0, 'max_dd': 15.6, 'ret_dd': 25.2},
    {'symbol': 'DOGE', 'wr': 73.9, 'pf': 4.8, 'max_cl': 5, 'ann_ret': 417.0, 'max_dd': None, 'ret_dd': None},
    {'symbol': 'BCH', 'wr': 74.6, 'pf': 5.0, 'max_cl': 5, 'ann_ret': 436.0, 'max_dd': 11.1, 'ret_dd': 39.3},
    {'symbol': 'LTC', 'wr': 76.0, 'pf': 6.51, 'max_cl': 3, 'ann_ret': 430.0, 'max_dd': 7.0, 'ret_dd': 61.4},
    {'symbol': 'XMR', 'wr': 76.6, 'pf': 4.7, 'max_cl': 5, 'ann_ret': 430.0, 'max_dd': 12.3, 'ret_dd': 35.0},
    {'symbol': 'FET', 'wr': 77.7, 'pf': 7.1, 'max_cl': 4, 'ann_ret': 428.0, 'max_dd': 6.8, 'ret_dd': 62.9},
    {'symbol': 'OP', 'wr': 76.0, 'pf': 7.0, 'max_cl': 4, 'ann_ret': 438.0, 'max_dd': 10.1, 'ret_dd': 43.4},
    {'symbol': 'WLD', 'wr': 75.8, 'pf': 7.2, 'max_cl': 5, 'ann_ret': 406.0, 'max_dd': 11.2, 'ret_dd': 36.2},
    {'symbol': 'ADA', 'wr': 75.9, 'pf': 8.05, 'max_cl': 3, 'ann_ret': 402.0, 'max_dd': 6.8, 'ret_dd': 59.1},
    {'symbol': 'SUI', 'wr': 75.7, 'pf': 5.8, 'max_cl': 5, 'ann_ret': 427.0, 'max_dd': 9.2, 'ret_dd': 46.4},
    {'symbol': 'TAO', 'wr': 78.4, 'pf': 7.2, 'max_cl': 4, 'ann_ret': 426.0, 'max_dd': 9.6, 'ret_dd': 44.4},
    {'symbol': 'AAVE', 'wr': 76.3, 'pf': 6.5, 'max_cl': 5, 'ann_ret': 463.0, 'max_dd': 8.3, 'ret_dd': 55.8},
    {'symbol': 'AVAX', 'wr': 75.5, 'pf': 4.8, 'max_cl': 5, 'ann_ret': 394.0, 'max_dd': 13.6, 'ret_dd': 29.0},
    {'symbol': 'NEAR', 'wr': 76.0, 'pf': 6.0, 'max_cl': 5, 'ann_ret': 414.0, 'max_dd': 15.3, 'ret_dd': 27.1},
    {'symbol': 'LINK', 'wr': 75.5, 'pf': 5.4, 'max_cl': 4, 'ann_ret': 439.0, 'max_dd': 12.7, 'ret_dd': 34.6},
    {'symbol': 'HYPE', 'wr': 79.3, 'pf': 12.46, 'max_cl': 3, 'ann_ret': None, 'max_dd': 5.1, 'ret_dd': None},
    {'symbol': 'ORDI', 'wr': 75.7, 'pf': 10.34, 'max_cl': 5, 'ann_ret': None, 'max_dd': 5.2, 'ret_dd': None},
    {'symbol': 'TIA', 'wr': 76.1, 'pf': 5.18, 'max_cl': 4, 'ann_ret': None, 'max_dd': 7.2, 'ret_dd': None},
    {'symbol': 'ENA', 'wr': 75.6, 'pf': 13.89, 'max_cl': 4, 'ann_ret': None, 'max_dd': 5.1, 'ret_dd': None},
    {'symbol': 'RENDER', 'wr': 74.5, 'pf': 7.45, 'max_cl': 4, 'ann_ret': None, 'max_dd': 7.7, 'ret_dd': None},
]

liquidity_map = {
    'BTC': '2', 'ETH': '2', 'SOL': '1', 'BNB': '2', 'XRP': '2', 'DOGE': '2',
    'AVAX': '1', 'ADA': '1', 'LINK': '1',
    'NEAR': '1', 'SUI': '1', 'BCH': '1', 'LTC': '1', 'XMR': '1',
    'WLD': '2', 'OP': '2', 'AAVE': '2', 'FET': '2', 'TAO': '2',
    'HYPE': '2', 'ORDI': '1', 'TIA': '1', 'ENA': '2', 'RENDER': '2',
}

def _safe_num(v, default=-1.0):
    return default if v is None else float(v)


def _liquidity_sort_key(item):
    liquidity = str(item.get('liquidity', 'c'))
    if liquidity == '2':
        return 0
    if liquidity == '1':
        return 1
    return 2


def _score(item):
    wr = _safe_num(item.get('wr'), 0.0)
    pf = _safe_num(item.get('pf'), 0.0)
    ret_dd = _safe_num(item.get('ret_dd'), -5.0)
    max_dd = _safe_num(item.get('max_dd'), 40.0)
    max_cl = _safe_num(item.get('max_cl'), 9.0)
    missing_penalty = 15.0 if item.get('max_dd') is None or item.get('max_cl') is None else 0.0
    return wr * 0.35 + pf * 3.5 + ret_dd * 0.25 + (100.0 - max_dd) * 0.08 + (6.0 - max_cl) * 2.5 - missing_penalty


def _assign_tier(item):
    symbol = str(item['symbol'])
    wr = _safe_num(item.get('wr'), 0.0)
    pf = _safe_num(item.get('pf'), 0.0)
    max_cl = item.get('max_cl')
    max_dd = item.get('max_dd')

    if max_cl is None or max_dd is None:
        if wr >= 75.0 and pf >= 10.0:
            return 'B2'
        if wr >= 71.0 and pf >= 10.0:
            return 'C1'
        return 'C2'

    max_cl_int = int(max_cl)
    max_dd_float = float(max_dd)

    if wr >= 76.0 and pf >= 8.0 and max_cl_int <= 4 and max_dd_float <= 7.0:
        return 'A1'

    if wr >= 75.0 and pf >= 7.0 and max_cl_int <= 4 and max_dd_float <= 8.0:
        return 'A2'

    if wr >= 75.0 and pf >= 6.0 and max_cl_int <= 4 and max_dd_float <= 10.0:
        return 'B1'

    if wr >= 74.0 and pf >= 5.0 and max_cl_int <= 5 and max_dd_float <= 12.0:
        return 'B2'

    if wr >= 72.0 and pf >= 4.5 and max_cl_int <= 5 and max_dd_float <= 16.0:
        return 'C1'

    return 'C2'


for c in data:
    c['liquidity'] = liquidity_map.get(c['symbol'], 'c')
    c['score'] = _score(c)
    c['tier'] = _assign_tier(c)

tier_order = {'A1': 0, 'A2': 1, 'B1': 2, 'B2': 3, 'C1': 4, 'C2': 5}
data.sort(key=lambda x: (tier_order.get(x['tier'], 99), _liquidity_sort_key(x), -x['score']))

print("=" * 100)
print("严格分层分类 (新增 HYPE/ORDI/TIA/ENA/RENDER)")
print("=" * 100)
print()
print(f"{'等级':<6} {'币种':<8} {'WR%':<8} {'PF':<8} {'CL':<6} {'年化%':<10} {'回撤%':<10} {'R/D':<8}")
print("-" * 100)

for coin in data:
    cl = '-' if coin['max_cl'] is None else f"{int(coin['max_cl'])}"
    ann = '-' if coin['ann_ret'] is None else f"{float(coin['ann_ret']):.0f}%"
    dd = '-' if coin['max_dd'] is None else f"{float(coin['max_dd']):.1f}%"
    rd = '-' if coin['ret_dd'] is None else f"{float(coin['ret_dd']):.1f}"
    print(f"{coin['tier']:<6} {coin['symbol']:<8} {coin['wr']:>6.1f}% {coin['pf']:>7.2f} {cl:>5} {ann:>9} {dd:>9} {rd:>7}")

print()
print("=" * 100)
print("汇总")
print("=" * 100)

for tier in ['A1', 'A2', 'B1', 'B2', 'C1', 'C2']:
    members = [c['symbol'] for c in data if c['tier'] == tier]
    print(f"\n{tier}: {', '.join(members) or '无'}")