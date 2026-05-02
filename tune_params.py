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

def load_data(c):
    return pl.read_parquet(f'data/{COIN_MAP[c][1]}')

def tune(coin, base_params):
    df = load_data(coin)
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    
    ol, oh = base_params['omega']
    eg = base_params['edge']
    vm = base_params['vol_max']
    at = base_params['atr']
    tr = base_params['trail']
    mr = base_params['max_rr']
    cd = base_params['cooldown']
    cf = base_params['confirm']
    
    variations = []
    for t in [tr - 0.1, tr, tr + 0.1]:
        for a in [at - 2, at, at + 2]:
            for m in [mr - 1, mr, mr + 1]:
                for c in [cd - 2, cd, cd + 2]:
                    for f in [cf - 1, cf, cf + 1]:
                        if t > 0 and a > 0 and m > 0:
                            variations.append((a, t, m, c, f))
    
    best = None
    best_m = None
    best_score = -999
    
    for at_, tr_, mr_, cd_, cf_ in variations:
        try:
            sig_r, sig_s = gen_signals(
                ind['omega'], ind['is_event'], ind['vol_ratio'],
                ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                ind['c'], ol, oh, vm, eg, False,
            )
            if len(sig_r) < 50:
                continue
            
            prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'],
                       sig_r, sig_s, at_, 60, tr_, mr_, cd_, cf_, 960, 0.0006)
            if len(prs) < 50:
                continue
            
            m = calc_metrics(prs, years, 0.05)
            if not isinstance(m, dict):
                continue
            
            wr = m['wr']
            ann = m['ann_pct']
            dd = m['dd_pct']
            cl = m['max_cl']
            
            if wr >= 0.65 and ann >= 600 and dd <= 20 and cl < 5:
                score = ann * wr / dd
                if score > best_score:
                    best_score = score
                    best = (at_, tr_, mr_, cd_, cf_)
                    best_m = m
                    print(f"  {coin}: FOUND! ann={ann:.0f}% dd={dd:.0f}% wr={wr*100:.1f}% cl={cl}")
        except:
            continue
    
    return best, best_m

base_configs = {
    'BTC': {'omega': [1.4, 6.0], 'edge': 0.006, 'vol_max': 0.8, 'atr': 12.0, 'trail': 0.6, 'max_rr': 5.0, 'cooldown': 3, 'confirm': 2},
    'ETH': {'omega': [1.0, 5.0], 'edge': 0.006, 'vol_max': 0.8, 'atr': 12.0, 'trail': 0.5, 'max_rr': 6.0, 'cooldown': 3, 'confirm': 2},
    'SOL': {'omega': [1.4, 8.0], 'edge': 0.01, 'vol_max': 1.0, 'atr': 10.0, 'trail': 0.6, 'max_rr': 6.0, 'cooldown': 3, 'confirm': 1},
    'BNB': {'omega': [1.4, 8.0], 'edge': 0.005, 'vol_max': 1.0, 'atr': 12.0, 'trail': 0.5, 'max_rr': 5.0, 'cooldown': 5, 'confirm': 1},
    'DOGE': {'omega': [1.6, 6.0], 'edge': 0.008, 'vol_max': 0.8, 'atr': 8.0, 'trail': 0.4, 'max_rr': 4.0, 'cooldown': 5, 'confirm': 1},
    'XRP': {'omega': [2.0, 999.0], 'edge': 0.005, 'vol_max': 0.8, 'atr': 8.0, 'trail': 0.6, 'max_rr': 6.0, 'cooldown': 5, 'confirm': 2},
}

print("=" * 70)
print("TUNING: WR>=65%, Ann>=600%, DD<=20%, MaxCL<5")
print("=" * 70)

results = {}
for coin in ['BTC', 'ETH', 'SOL', 'BNB', 'DOGE', 'XRP']:
    print(f"\n{coin}: tuning...")
    params, m = tune(coin, base_configs[coin])
    results[coin] = (params, m)
    
    if m:
        print(f"  Result: ann={m['ann_pct']:.0f}% dd={m['dd_pct']:.0f}% wr={m['wr']*100:.1f}% cl={m['max_cl']}")

print("\n" + "=" * 70)
print("SUMMARY:")
print("=" * 70)
print("Coin | Ann% | DD% | WR% | CL | PASS")
print("-" * 45)
for coin, (params, m) in results.items():
    if m:
        wr = m['wr'] * 100
        ann = m['ann_pct']
        dd = m['dd_pct']
        cl = m['max_cl']
        status = "YES" if (wr >= 65 and ann >= 600 and dd <= 20 and cl < 5) else "NO"
        print(f"{coin:4} | {ann:5.0f} | {dd:4.0f} | {wr:5.1f} | {cl:2.0f} | {status}")
    else:
        print(f"{coin:4}: NO SOLUTION")