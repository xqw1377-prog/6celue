import json
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics
import polars as pl
from pathlib import Path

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

def optimize(coin):
    df = load_data(coin)
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    
    omega_lows = [0.8, 1.0, 1.2, 1.4, 1.6, 1.8, 2.0]
    omega_highs = [4.0, 5.0, 6.0, 8.0, 999.0]
    edges = [0.004, 0.005, 0.006, 0.008, 0.01]
    vol_maxs = [0.7, 0.8, 0.9, 1.0]
    
    atrs = [8.0, 10.0, 12.0, 15.0]
    trails = [0.2, 0.3, 0.4, 0.5, 0.6]
    max_rrs = [3.0, 4.0, 5.0, 6.0]
    cds = [3, 5, 10]
    cfs = [0, 1, 2]
    
    best = None
    best_m = None
    
    total = len(omega_lows) * len(omega_highs) * len(edges) * len(vol_maxs) * len(atrs) * len(trails) * len(max_rrs) * len(cds) * len(cfs)
    print(f"{coin}: testing {total} combinations...")
    
    count = 0
    for ol in omega_lows:
        for oh in omega_highs:
            if ol >= oh:
                continue
            for eg in edges:
                for vm in vol_maxs:
                    for at in atrs:
                        for tr in trails:
                            for mr in max_rrs:
                                for cd in cds:
                                    for cf in cfs:
                                        count += 1
                                        try:
                                            sig_r, sig_s = gen_signals(
                                                ind['omega'], ind['is_event'], ind['vol_ratio'],
                                                ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                                                ind['c'], ol, oh, vm, eg, False,
                                            )
                                            if len(sig_r) < 50:
                                                continue
                                            
                                            prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'],
                                                      sig_r, sig_s, at, 60, tr, mr, cd, cf, 960, 0.0006)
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
                                                if best is None or score > best[0]:
                                                    best = (score, ol, oh, eg, vm, at, tr, mr, cd, cf)
                                                    best_m = m
                                                    print(f"  FOUND: wr={wr*100:.1f}% ann={ann:.0f}% dd={dd:.0f}% cl={cl}")
                                        except:
                                            continue
    
    return best, best_m

results = {}
coins = ['BTC', 'ETH', 'SOL', 'BNB', 'DOGE', 'XRP']

print("=" * 70)
print("OPTIMIZATION: WR>=65%, Ann>=600%, DD<=20%, MaxCL<5")
print("=" * 70)

for coin in coins:
    params, m = optimize(coin)
    results[coin] = (params, m)
    print()

print("=" * 70)
print("RESULTS:")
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