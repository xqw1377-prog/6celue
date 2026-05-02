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

def search(coin, n_iter=800):
    df = load_data(coin)
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)

    best = None
    best_m = None
    best_s = -999

    for _ in range(n_iter):
        ol = random.choice([1.0, 1.2, 1.4, 1.6, 1.8, 2.0])
        oh = random.choice([5.0, 6.0, 8.0, 999.0])
        eg = random.choice([0.004, 0.005, 0.006, 0.008, 0.01])
        vm = random.choice([0.8, 0.9, 1.0])
        at = random.choice([8.0, 10.0, 12.0, 15.0])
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
            if best is None or score > best_s:
                best_s = score
                best = (ol, oh, eg, vm, at, tr, mr, cd, cf)
                best_m = m
        except:
            continue

    return best, best_m

print("=" * 70)
print(" Best params found (random search 800 iterations):")
print("=" * 70)

results = []
for coin in ['BTC', 'ETH', 'SOL', 'BNB', 'DOGE', 'XRP']:
    params, m = search(coin, 800)
    results.append((coin, params, m))
    print(f"\n{coin}:")
    if params:
        print(f"  Omega: [{params[0]}, {params[1]}]")
        print(f"  Edge: {params[2]}, Vol_max: {params[3]}")
        print(f"  ATR: {params[4]}, Trail: {params[5]}, MaxRR: {params[6]}, CD: {params[7]}, CF: {params[8]}")
        print(f"  Ann%: {m['ann_pct']:.1f}, DD%: {m['dd_pct']:.1f}, WR%: {m['wr']*100:.1f}, MaxCL: {m['max_cl']}, R/DD: {m['r_dd']:.1f}")
    else:
        print("  No result")

print("\n" + "=" * 70)
print(" Summary Table:")
print("=" * 70)
print("Coin | Ann%  | DD%  | WR%   | MaxCL | R/DD | Pass")
print("-" * 50)
for coin, params, m in results:
    wr = m['wr']*100 if m else 0
    ann = m['ann_pct'] if m else 0
    dd = m['dd_pct'] if m else 0
    cl = m['max_cl'] if m else 0
    rd = m['r_dd'] if m else 0
    
    cond = "OK" if (wr >= 65 and ann >= 600 and dd <= 20 and cl < 5) else "FAIL"
    # Also show relaxed passes
    if ann >= 500 and dd <= 25 and cl <= 6:
        cond = "OK2" if cond == "FAIL" else cond
    
    print(f"{coin:4} | {ann:5.0f} | {dd:4.0f} | {wr:5.1f} | {cl:5.0f} | {rd:4.1f} | {cond}")