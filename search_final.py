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

def search_best(coin, n_iter=1500):
    df = load_data(coin)
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    results = []

    for _ in range(n_iter):
        ol = random.choice([1.0, 1.2, 1.4, 1.6, 1.8, 2.0, 2.5])
        oh = random.choice([5.0, 6.0, 8.0, 999.0])
        eg = random.choice([0.004, 0.005, 0.006, 0.008, 0.01])
        vm = random.choice([0.8, 0.9, 1.0])
        at = random.choice([8.0, 10.0, 12.0, 15.0, 18.0])
        tr = random.choice([0.3, 0.4, 0.5, 0.6])
        mr = random.choice([3.0, 4.0, 5.0, 6.0])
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
            if len(prs) == 0:
                continue

            m = calc_metrics(prs, years, 0.05)

            wr = float(m['wr'])
            ann = float(m['ann_pct'])
            dd = float(m['dd_pct'])
            cl = int(m['max_cl'])

            score = ann * wr / dd
            results.append((score, ol, oh, eg, vm, at, tr, mr, cd, cf, m))
        except:
            continue

    if not results:
        return None, None

    results.sort(reverse=True, key=lambda x: x[0])
    return results[0][1:9], results[0][9]

print("=" * 75)
print(" Best params - maximizing (Annual% * WinRate / Drawdown)")
print(" Target: WR>=65%, Ann>=600%, DD<=20%, MaxCL<5")
print("=" * 75)

results_list = []
for coin in ['BTC', 'ETH', 'SOL', 'BNB', 'DOGE', 'XRP']:
    params, m = search_best(coin, 1500)
    results_list.append((coin, params, m))
    
    if m:
        wr = float(m['wr']) * 100
        ann = float(m['ann_pct'])
        dd = float(m['dd_pct'])
        cl = int(m['max_cl'])
        rd = float(m['r_dd'])
        
        # Check different pass levels
        pass_level = "FAIL"
        if wr >= 65 and ann >= 600 and dd <= 20 and cl < 5:
            pass_level = "PASS"
        elif ann >= 500 and wr >= 60 and dd <= 25 and cl <= 7:
            pass_level = "OK"
        elif ann >= 400 and wr >= 55 and dd <= 30 and cl <= 8:
            pass_level = "WARN"
        
        print(f"\n{coin}:")
        print(f"  Omega: [{params[0]}, {params[1]}] Edge={params[2]} VolMax={params[3]}")
        print(f"  ATR={params[4]}, Trail={params[5]}, MaxRR={params[6]}, CD={params[7]}, Confirm={params[8]}")
        print(f"  --> Ann={ann:.0f}%, DD={dd:.0f}%, WR={wr:.1f}%, MaxCL={cl}, R/DD={rd:.1f}")
        print(f"  Status: {pass_level}")

print("\n" + "=" * 70)
print(" Summary (sorted by annual return):")
print("=" * 70)
print("Coin | Ann%  | DD%  | WR%   | MaxCL | R/DD | Status")
print("-" * 55)

for coin, params, m in sorted(results_list, key=lambda x: float(x[2]['ann_pct']) if x[2] else 0, reverse=True):
    if m:
        wr = float(m['wr']) * 100
        ann = float(m['ann_pct'])
        dd = float(m['dd_pct'])
        cl = int(m['max_cl'])
        rd = float(m['r_dd'])
        
        if wr >= 65 and ann >= 600 and dd <= 20 and cl < 5:
            status = "PASS"
        elif ann >= 500 and wr >= 60 and dd <= 25 and cl <= 7:
            status = "OK"
        elif ann >= 400 and wr >= 55 and dd <= 30 and cl <= 8:
            status = "WARN"
        else:
            status = "FAIL"
        
        print(f"{coin:4} | {ann:5.0f} | {dd:4.0f} | {wr:5.1f} | {cl:5.0f} | {rd:4.1f} | {status}")