import json
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics
import polars as pl
from pathlib import Path
import itertools

COIN_MAP = {
    'BTC': ('btc02_golden.json', 'btc_futures_3m_4y.parquet'),
    'ETH': ('eth02_golden.json', 'eth_futures_3m_4y.parquet'),
    'SOL': ('sol02_golden.json', 'sol_futures_3m_4y.parquet'),
    'BNB': ('bnb02_golden.json', 'bnb_futures_3m_4y.parquet'),
    'DOGE': ('doge02_golden.json', 'doge_futures_3m_4y.parquet'),
    'XRP': ('xrp02_golden.json', 'xrp_futures_3m_4y.parquet'),
}

def load_config(c):
    with open(f'config/strategies/{COIN_MAP[c][0]}', encoding='utf-8') as f:
        return json.load(f)

def load_data(c):
    return pl.read_parquet(f'data/{COIN_MAP[c][1]}')

def find_best(coin, criteria):
    cfg = load_config(coin)
    sig = cfg['signal']
    df = load_data(coin)
    ind = precompute(df)
    n_bars = len(df)
    years = n_bars / (365.25 * 24 * 20)

    omegas = [(1.0, 999.0), (1.2, 999.0), (1.4, 5.0), (1.6, 5.0), (1.8, 6.0), (2.0, 6.0)]
    edges = [0.004, 0.005, 0.006, 0.008]
    vol_maxs = [0.8, 0.9, 1.0]
    atrs = [8.0, 10.0, 12.0, 15.0]
    trails = [0.2, 0.3, 0.4, 0.5, 0.6]
    max_rrs = [3.0, 4.0, 5.0, 6.0]
    cds = [3, 5, 10]
    cfs = [0, 1, 2]

    best = None
    best_m = None

    for ol, oh in omegas:
        for eg in edges:
            for vm in vol_maxs:
                for at in atrs:
                    for tr in trails:
                        for mr in max_rrs:
                            for cd in cds:
                                for cf in cfs:
                                    try:
                                        sig_r, sig_s = gen_signals(
                                            ind['omega'], ind['is_event'], ind['vol_ratio'],
                                            ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                                            ind['c'], ol, oh, vm, eg, False,
                                        )
                                        if len(sig_r) < 20:
                                            continue

                                        prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'],
                                                  sig_r, sig_s, at, 60, tr, mr, cd, cf, 960, 0.0006)
                                        if len(prs) == 0:
                                            continue
                                        
                                        m = calc_metrics(prs, years, 0.05)
                                        
                                        wr = float(m['wr'])
                                        ann = float(m['ann_pct'])
                                        dd = float(m['dd_pct'])
                                        cl = int(m['max_cl'])

                                        ok = True
                                        for k, v in criteria.items():
                                            if k == 'wr' and wr < v: ok = False
                                            elif k == 'ann' and ann < v: ok = False
                                            elif k == 'dd' and dd > v: ok = False
                                            elif k == 'cl' and cl >= v: ok = False

                                        if ok:
                                            score = ann * wr / dd
                                            if best is None or score > best[0]:
                                                best = (score, ol, oh, eg, vm, at, tr, mr, cd, cf)
                                                best_m = m
                                    except:
                                        continue

    if best:
        return best[1:], best_m
    return None, None

criteria_list = [
    {'wr': 0.65, 'ann': 600, 'dd': 20, 'cl': 5},
    {'wr': 0.65, 'ann': 600, 'dd': 20, 'cl': 6},
    {'wr': 0.65, 'ann': 550, 'dd': 20, 'cl': 5},
    {'wr': 0.60, 'ann': 500, 'dd': 25, 'cl': 6},
]

for coin in ['BTC', 'ETH', 'SOL', 'BNB', 'DOGE', 'XRP']:
    print(f"\n{'='*60}")
    print(f" Searching {coin}...")
    
    for i, crit in enumerate(criteria_list):
        params, m = find_best(coin, crit)
        if params:
            print(f" Criteria {i+1}: {crit}")
            print(f"   omega=[{params[0]}, {params[1]}], edge={params[2]}, vol_max={params[3]}")
            print(f"   atr={params[4]}, trail={params[5]}, max_rr={params[6]}, cooldown={params[7]}, confirm={params[8]}")
            print(f"   ann={m['ann_pct']:.1f}%, dd={m['dd_pct']:.1f}%, wr={m['wr']*100:.1f}%, cl={m['max_cl']}, r_dd={m['r_dd']:.1f}")
            break
    else:
        print(f"   No valid params found, finding best effort...")
        params, m = find_best(coin, {'wr': 0.50, 'ann': 0, 'dd': 100, 'cl': 20})
        if params:
            print(f"   Best: ann={m['ann_pct']:.1f}%, dd={m['dd_pct']:.1f}%, wr={m['wr']*100:.1f}%, cl={m['max_cl']}")