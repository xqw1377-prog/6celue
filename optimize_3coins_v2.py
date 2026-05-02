import json
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics
import polars as pl
from pathlib import Path
import time
import itertools

ROOT = Path(__file__).resolve().parent
COIN_MAP = {
    'BTC': ('btc02_golden.json', 'btc_futures_3m_4y.parquet'),
    'ETH': ('eth02_golden.json', 'eth_futures_3m_4y.parquet'),
    'SOL': ('sol02_golden.json', 'sol_futures_3m_4y.parquet'),
}

def load_data(c):
    return pl.read_parquet(ROOT / 'data' / COIN_MAP[c][1])

def optimize_coin(coin):
    t0 = time.time()
    df = load_data(coin)
    ind = precompute(df)
    n_bars = len(df)
    years = n_bars / (365.25 * 24 * 20)

    print(f"\nOptimizing {coin}...")

    best_score = -999
    best_params = None
    best_metrics = None
    
    omega_low_opts = [1.0, 1.2, 1.4, 1.6, 1.8, 2.0]
    omega_high_opts = [5.0, 6.0, 7.0, 8.0, 999.0]
    edge_opts = [0.004, 0.005, 0.006, 0.008]
    vol_max_opts = [0.8, 0.9, 1.0]
    atr_sl_opts = [8.0, 10.0, 12.0, 15.0]
    trail_opts = [0.4, 0.5, 0.6, 0.7]
    max_rr_opts = [3.5, 4.0, 4.5, 5.0, 6.0]
    cooldown_opts = [2, 3, 4, 5]
    confirm_opts = [0, 1, 2]

    configs = list(itertools.product(
        omega_low_opts, omega_high_opts, edge_opts, vol_max_opts,
        atr_sl_opts, trail_opts, max_rr_opts, cooldown_opts, confirm_opts
    ))
    total = len(configs)
    print(f"Total tests: {total}")
    
    cnt = 0
    for ol, oh, edge, vm, atr_sl, trail, max_rr, cd, cf in configs:
        cnt += 1
        if ol >= oh:
            continue
        try:
            sig_r, sig_s = gen_signals(
                ind['omega'], ind['is_event'], ind['vol_ratio'],
                ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                ind['c'], ind['adx'], ind['pdi'], ind['mdi'],
                ol, oh, vm, edge, True, False,
            )
            if len(sig_r) < 20:
                continue
            
            prs = bt_v4(
                ind['h'], ind['lo'], ind['c'], ind['o'],
                sig_r, sig_s, atr_sl, 60, trail, max_rr,
                cd, cf, 960, 0.0006,
            )
            if len(prs) == 0:
                continue
            m = calc_metrics(prs, years, 0.05)

            wr = float(m['wr'])
            ann = float(m['ann_pct'])
            dd = float(m['dd_pct'])
            max_cl = int(m['max_cl'])
            pf = float(m['pf'])

            if wr >= 0.60 and ann >= 300 and pf >= 1.8:
                score = ann * wr * (1.0/max(dd,1)) * (1.0 / (max_cl + 1))
                if score > best_score:
                    best_score = score
                    best_params = {'omega_low': ol, 'omega_high': oh, 'edge': edge, 'vol_max': vm,
                        'atr': atr_sl, 'trail': trail, 'max_rr': max_rr, 'cooldown': cd, 'confirm': cf}
                    best_metrics = m
                    print(f"  [{cnt}] FOUND: ann={ann}%, dd={dd}%, wr={wr*100:.1f}%, cl={max_cl}, pf={pf:.2f}")
        except Exception as e:
            continue

    print(f"{coin} done in {time.time()-t0:.1f}s")
    return best_params, best_metrics

print("=" * 60)
print(" Optimizing: lenient constraints for exploration")
print("=" * 60)

results = {}
for coin in ['BTC', 'ETH', 'SOL']:
    params, m = optimize_coin(coin)
    results[coin] = (params, m)
    print(f"\nResult for {coin}:")
    if params:
        print(f"  Omega: [{params['omega_low']}, {params['omega_high']}], edge={params['edge']}, vol_max={params['vol_max']}")
        print(f"  Exit: atr={params['atr']}, trail={params['trail']}, max_rr={params['max_rr']}, cooldown={params['cooldown']}, confirm={params['confirm']}")
        print(f"  Metrics: ann={m['ann_pct']}%, dd={m['dd_pct']}%, wr={m['wr']*100:.1f}%, max_cl={m['max_cl']}, pf={m['pf']:.2f}")
    else:
        print("  No valid params found")

print("\n" + "=" * 60)
print(" Summary:")
print("=" * 60)
for coin, (p, m) in results.items():
    if p:
        print(f"{coin}: ann={m['ann_pct']}%, dd={m['dd_pct']}%, wr={m['wr']*100:.1f}%, cl={m['max_cl']}, pf={m['pf']:.2f}")
    else:
        print(f"{coin}: FAIL")