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
    'BNB': ('bnb02_golden.json', 'bnb_futures_3m_4y.parquet'),
    'DOGE': ('doge02_golden.json', 'doge_futures_3m_4y.parquet'),
    'XRP': ('xrp02_golden.json', 'xrp_futures_3m_4y.parquet'),
}

def load_config(c):
    with open(ROOT / 'config' / 'strategies' / COIN_MAP[c][0], encoding='utf-8') as f:
        return json.load(f)

def load_data(c):
    return pl.read_parquet(ROOT / 'data' / COIN_MAP[c][1])

atr_sl_opts = [8.0, 10.0, 12.0, 15.0, 18.0]
trail_opts = [0.2, 0.3, 0.4, 0.5, 0.6, 0.7]
max_rr_opts = [3.0, 4.0, 5.0, 6.0, 8.0]
cooldown_opts = [3, 5, 10]
confirm_opts = [0, 1, 2]

def optimize_coin(coin):
    t0 = time.time()
    cfg = load_config(coin)
    sig = cfg['signal']
    df = load_data(coin)
    ind = precompute(df)
    n_bars = len(df)
    years = n_bars / (365.25 * 24 * 20)

    omega_low_opts = [1.0, 1.2, 1.4, 1.6, 1.8, 2.0]
    omega_high_opts = [4.0, 5.0, 6.0, 8.0, 999.0]
    edge_opts = [0.004, 0.005, 0.006, 0.008, 0.01]
    vol_max_opts = [0.8, 0.9, 1.0]
    adx_filter_opts = [False]

    total_tests = len(omega_low_opts) * len(omega_high_opts) * len(edge_opts) * len(vol_max_opts) * len(atr_sl_opts) * len(trail_opts) * len(max_rr_opts) * len(adx_filter_opts)
    print(f"{coin}: {total_tests} tests...")

    best_score = -999
    best_params = None
    best_metrics = None

    for use_af in adx_filter_opts:
        for ol in omega_low_opts:
            for oh in omega_high_opts:
                if ol >= oh:
                    continue
                for edge in edge_opts:
                    for vm in vol_max_opts:
                        for atr_sl in atr_sl_opts:
                            for trail in trail_opts:
                                for max_rr in max_rr_opts:
                                    for cd in cooldown_opts:
                                        for cf in confirm_opts:
                                            try:
                                                sig_r, sig_s = gen_signals(
                                                    ind['omega'], ind['is_event'], ind['vol_ratio'],
                                                    ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
                                                    ind['c'], ind['adx'], ind['pdi'], ind['mdi'],
                                                    ol, oh, vm, edge, True, use_af,
                                                )
                                                if len(sig_r) < 10:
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

                                                if wr >= 0.70 and ann >= 400 and dd <= 25 and max_cl <= 3 and pf >= 2.0:
                                                    score = ann * wr * (1.0/dd) * (1.0 / (max_cl + 1))
                                                    if score > best_score:
                                                        best_score = score
                                                        best_params = {'omega_low': ol, 'omega_high': oh, 'edge': edge, 'vol_max': vm,
                                                            'atr': atr_sl, 'trail': trail, 'max_rr': max_rr, 'cooldown': cd, 'confirm': cf, 'adx_filter': use_af}
                                                        best_metrics = m
                                                        print(f"  FOUND: ann={ann}%, dd={dd}%, wr={wr*100:.1f}%, cl={max_cl}, pf={pf:.2f}, adx={use_af}")
                                            except Exception as e:
                                                continue

    print(f"{coin} done in {time.time()-t0:.1f}s")
    return best_params, best_metrics

print("=" * 60)
print(" Optimizing with ADX filter: WR>=70%, PF>=2, CL<=3")
print("=" * 60)

results = {}
for coin in ['BTC', 'ETH', 'SOL']:
    params, m = optimize_coin(coin)
    results[coin] = (params, m)
    print(f"\nResult for {coin}:")
    if params:
        print(f"  Omega: [{params['omega_low']}, {params['omega_high']}], edge={params['edge']}, vol_max={params['vol_max']}")
        print(f"  Exit: atr={params['atr']}, trail={params['trail']}, max_rr={params['max_rr']}, cooldown={params['cooldown']}, confirm={params['confirm']}")
        print(f"  ADX Filter: {params.get('adx_filter', False)}")
        print(f"  Metrics: ann={m['ann_pct']}%, dd={m['dd_pct']}%, wr={m['wr']*100:.1f}%, max_cl={m['max_cl']}, r_dd={m['r_dd']:.1f}, pf={m['pf']:.2f}")
    else:
        print("  No valid params found")

print("\n" + "=" * 60)
print(" Summary:")
print("=" * 60)
for coin, (p, m) in results.items():
    if p:
        adx = p.get('adx_filter', False)
        print(f"{coin}: ann={m['ann_pct']}%, dd={m['dd_pct']}%, wr={m['wr']*100:.1f}%, cl={m['max_cl']}, pf={m['pf']:.2f}, adx={adx}")
    else:
        print(f"{coin}: FAIL")