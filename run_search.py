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

    best = None
    best_m = None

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
            if not isinstance(m, dict):
                continue

            wr = m['wr']
            ann = m['ann_pct']
            dd = m['dd_pct']
            cl = m['max_cl']

            score = ann * wr / dd
            if best is None or score > best[0]:
                best = (score, ol, oh, eg, vm, at, tr, mr, cd, cf)
                best_m = m
        except:
            continue

    if best:
        return best[1:], best_m
    return None, None

print("=" * 70)
print("Best params for 6 coins [1500 random configs each]:")
print("Target: WR>=65%, Ann>=600%, DD<=20%, MaxCL<5")
print("=" * 70)

results_all = []
for coin in ['BTC', 'ETH', 'SOL', 'BNB', 'DOGE', 'XRP']:
    params, m = search_best(coin, 1500)
    results_all.append((coin, params, m))
    
    print(f"\n{coin}:")
    if params:
        print(f"  Omega=[{params[0]}, {params[1]}] edge={params[2]} vol_max={params[3]}")
        print(f"  atr={params[4]} trail={params[5]} max_rr={params[6]} cd={params[7]} cf={params[8]}")
        
        wr = float(m['wr']) * 100
        ann = float(m['ann_pct'])
        dd = float(m['dd_pct'])
        cl = int(m['max_cl'])
        rd = float(m['r_dd'])
        
        status = "FAIL"
        if wr >= 65 and ann >= 600 and dd <= 20 and cl < 5:
            status = "PASS"
        elif ann >= 500 and wr >= 60 and dd <= 25 and cl <= 7:
            status = "OK"
        
        print(f"  => Ann={ann:.0f}%, DD={dd:.0f}%, WR={wr:.1f}%, CL={cl}, R/DD={rd:.1f} [{status}]")

print("\n" + "=" * 60)
print("Summary:")
print("Coin | Ann% | DD% | WR% | MaxCL | R/DD | Status")
print("-" * 50)
for coin, params, m in sorted(results_all, key=lambda x: float(x[2]['ann_pct']) if x[2] else 0, reverse=True):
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
        else:
            status = "FAIL"
        
        print(f"{coin:4} | {ann:5.0f} | {dd:4.0f} | {wr:5.1f} | {cl:5.0f} | {rd:4.1f} | {status}")