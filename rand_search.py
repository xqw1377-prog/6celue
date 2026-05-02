import json
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics
import polars as pl
from pathlib import Path
import random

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

def random_search(coin, n_iter=3000):
    df = load_data(coin)
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    
    best = None
    best_m = None
    
    for _ in range(n_iter):
        ol = random.choice([0.8, 1.0, 1.2, 1.4, 1.6, 1.8, 2.0])
        oh = random.choice([5.0, 6.0, 8.0, 999.0])
        eg = random.choice([0.005, 0.006, 0.008])
        vm = random.choice([0.8, 0.9, 1.0])
        at = random.choice([8, 10, 12, 15])
        tr = random.choice([0.3, 0.4, 0.5, 0.6])
        mr = random.choice([3, 4, 5, 6])
        cd = random.choice([3, 5, 10])
        cf = random.choice([0, 1, 2])
        
        try:
            sig_r, sig_s = gen_signals(
                ind['omega'], ind['is_event'], ind['vol_ratio'],
                ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                ind['c'], ol, oh, vm, eg, False,
            )
            if len(sig_r) < 30:
                continue
            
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
            
            # Track strict matches first
            if wr >= 0.65 and ann >= 600 and dd <= 20 and cl < 5:
                score = ann * wr / dd
                if best is None or score > best[0]:
                    best = (score, ol, oh, eg, vm, at, tr, mr, cd, cf)
                    best_m = m
        except:
            continue
    
    return best, best_m

print("=" * 75)
print("RANDOM SEARCH: 3000 iterations per coin")
print("Target: WR>=65%, Ann>=600%, DD<=20%, MaxCL<5")
print("=" * 75)

results = {}
for coin in ['BTC', 'ETH', 'SOL', 'BNB', 'DOGE', 'XRP']:
    best, m = random_search(coin, 3000)
    results[coin] = (best, m)
    
    if m:
        wr = m['wr'] * 100
        ann = m['ann_pct']
        dd = m['dd_pct']
        cl = m['max_cl']
        rd = m['r_dd']
        print(f"{coin}: ann={ann:.0f}% dd={dd:.0f}% wr={wr:.1f}% cl={cl} r/dd={rd:.1f}")
    else:
        print(f"{coin}: no strict match found")

print("\n" + "=" * 60)
print("BEST EFFORT for failing coins:")
print("=" * 60)

for coin in ['BTC', 'ETH', 'SOL', 'BNB', 'DOGE', 'XRP']:
    best, m = results[coin]
    if not m:
        # Find best by score
        df = load_data(coin)
        ind = precompute(df)
        years = len(df) / (365.25 * 24 * 20)
        
        best_overall = None
        best_m_overall = None
        
        for _ in range(5000):
            ol = random.choice([0.8, 1.0, 1.2, 1.4, 1.6, 1.8, 2.0])
            oh = random.choice([5.0, 6.0, 8.0, 999.0])
            eg = random.choice([0.005, 0.006, 0.008])
            vm = random.choice([0.8, 0.9, 1.0])
            at = random.choice([8, 10, 12, 15])
            tr = random.choice([0.3, 0.4, 0.5, 0.6])
            mr = random.choice([3, 4, 5, 6])
            cd = random.choice([3, 5, 10])
            cf = random.choice([0, 1, 2])
            
            try:
                sig_r, sig_s = gen_signals(
                    ind['omega'], ind['is_event'], ind['vol_ratio'],
                    ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                    ind['c'], ol, oh, vm, eg, False,
                )
                if len(sig_r) < 30:
                    continue
                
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
                
                score = ann * wr / dd
                if best_overall is None or score > best_overall[0]:
                    best_overall = (score, ol, oh, eg, vm, at, tr, mr, cd, cf)
                    best_m_overall = m
            except:
                continue
        
        if best_m_overall:
            wr = best_m_overall['wr'] * 100
            ann = best_m_overall['ann_pct']
            dd = best_m_overall['dd_pct']
            cl = best_m_overall['max_cl']
            rd = best_m_overall['r_dd']
            
            status = "WARN"
            if wr >= 60 and ann >= 500 and dd <= 25:
                status = "OK"
            
            print(f"{coin}: ann={ann:.0f}% dd={dd:.0f}% wr={wr:.1f}% cl={cl} r/dd={rd:.1f} [{status}]")