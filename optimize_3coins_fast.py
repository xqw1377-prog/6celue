import json
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics
import polars as pl
from pathlib import Path
import time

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

    print(f"Optimizing {coin}...")

    best_score = -999
    best_params = None
    best_metrics = None
    
    omega_configs = [
        (1.5, 7.0),
        (1.6, 8.0),
        (1.8, 8.0),
        (2.0, 8.0),
        (1.6, 6.0),
    ]
    edge_configs = [0.005, 0.006]
    atr_configs = [10.0, 12.0]
    trail_configs = [0.5, 0.6]
    max_rr_configs = [4.0, 5.0]
    cooldown_configs = [3]
    confirm_configs = [1]

    total = len(omega_configs) * len(edge_configs) * len(atr_configs) * len(trail_configs) * len(max_rr_configs)
    print(f"Total tests: {total}")
    
    cnt = 0
    for ol, oh in omega_configs:
        for edge in edge_configs:
            for atr_sl in atr_configs:
                for trail in trail_configs:
                    for max_rr in max_rr_configs:
                        for cd in cooldown_configs:
                            for cf in confirm_configs:
                                cnt += 1
                                try:
                                    sig_r, sig_s = gen_signals(
                                        ind['omega'], ind['is_event'], ind['vol_ratio'],
                                        ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                                        ind['c'], ind['adx'], ind['pdi'], ind['mdi'],
                                        ol, oh, 0.9, edge, True, False,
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

                                    if wr >= 0.65 and ann >= 400 and dd <= 25 and max_cl <= 5 and pf >= 2.0:
                                        score = ann * wr * (1.0/dd) * (1.0 / (max_cl + 1))
                                        if score > best_score:
                                            best_score = score
                                            best_params = {'omega_low': ol, 'omega_high': oh, 'edge': edge,
                                                'atr': atr_sl, 'trail': trail, 'max_rr': max_rr, 'cooldown': cd, 'confirm': cf}
                                            best_metrics = m
                                            print(f"  [{cnt}] FOUND: ann={ann}%, dd={dd}%, wr={wr*100:.1f}%, cl={max_cl}, pf={pf:.2f}")
                                except Exception as e:
                                    continue

    print(f"{coin} done in {time.time()-t0:.1f}s")
    return best_params, best_metrics

print("=" * 60)
print(" Optimizing: WR>=65%, PF>=2, CL<=5")
print("=" * 60)

results = {}
for coin in ['BTC', 'ETH', 'SOL']:
    params, m = optimize_coin(coin)
    results[coin] = (params, m)
    print(f"\nResult for {coin}:")
    if params:
        print(f"  Omega: [{params['omega_low']}, {params['omega_high']}], edge={params['edge']}")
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