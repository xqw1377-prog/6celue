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

def scan(coin):
    df = load_data(coin)
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    
    candidates = []
    
    omega_combos = [
        [0.8, 4.0], [0.8, 5.0], [0.8, 999.0],
        [1.0, 5.0], [1.0, 6.0], [1.0, 999.0],
        [1.2, 5.0], [1.2, 6.0], [1.2, 8.0], [1.2, 999.0],
        [1.4, 6.0], [1.4, 8.0], [1.4, 999.0],
        [1.6, 6.0], [1.6, 8.0], [1.6, 999.0],
        [1.8, 6.0], [1.8, 8.0], [1.8, 999.0],
        [2.0, 6.0], [2.0, 8.0], [2.0, 999.0],
    ]
    
    edge_combos = [0.004, 0.005, 0.006, 0.008, 0.01]
    vol_combos = [0.7, 0.8, 0.9, 1.0]
    
    for ol, oh in omega_combos:
        for eg in edge_combos:
            for vm in vol_combos:
                for at in [8, 10, 12, 15]:
                    for tr in [0.3, 0.4, 0.5, 0.6]:
                        for mr in [3, 4, 5, 6]:
                            for cd in [3, 5, 10]:
                                for cf in [0, 1, 2]:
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
                                        
                                        candidates.append({
                                            'params': (ol, oh, eg, vm, at, tr, mr, cd, cf),
                                            'metrics': m,
                                            'wr': wr,
                                            'ann': ann,
                                            'dd': dd,
                                            'cl': cl,
                                        })
                                    except:
                                        continue
    
    if not candidates:
        return None
    
    def sort_key(x):
        strict = x['wr'] >= 0.65 and x['ann'] >= 600 and x['dd'] <= 20 and x['cl'] < 5
        s = x['ann'] * x['wr'] / x['dd']
        return (strict, s)
    
    candidates.sort(key=sort_key, reverse=True)
    
    return candidates[:10]

print("=" * 75)
print("FULL PARAMETER SCAN FOR 6 COINS")
print("Target: WR>=65%, Ann>=600%, DD<=20%, MaxCL<5")
print("=" * 75)

results = {}
for coin in ['BTC', 'ETH', 'SOL', 'BNB', 'DOGE', 'XRP']:
    print(f"\n{coin}: scanning...", end=" ", flush=True)
    candidates = scan(coin)
    results[coin] = candidates
    if candidates:
        top = candidates[0]
        wr = top['wr'] * 100
        ann = top['ann']
        dd = top['dd']
        cl = top['cl']
        pass_strict = wr >= 65 and ann >= 600 and dd <= 20 and cl < 5
        print(f"best: ann={ann:.0f}% dd={dd:.0f}% wr={wr:.1f}% cl={cl} {'PASS' if pass_strict else 'FAIL'}")
    else:
        print("no data")

print("\n" + "=" * 75)
print("TOP RESULTS:")
print("=" * 75)

for coin, candidates in results.items():
    print(f"\n{coin}:")
    if candidates:
        for i in range(min(3, len(candidates))):
            c = candidates[i]
            ol, oh, eg, vm, at, tr, mr, cd, cf = c['params']
            wr = c['wr'] * 100
            ann = c['ann']
            dd = c['dd']
            cl = c['cl']
            rd = c['metrics']['r_dd']
            
            status = "PASS" if (wr >= 65 and ann >= 600 and dd <= 20 and cl < 5) else "WARN"
            
            print(f"  #{i+1}: omega=[{ol},{oh}] edge={eg} vol_max={vm}")
            print(f"      atr={at} trail={tr} max_rr={mr} cd={cd} cf={cf}")
            print(f"      => ann={ann:.0f}% dd={dd:.0f}% wr={wr:.1f}% cl={cl} r/dd={rd:.1f} [{status}]")
    else:
        print("  No candidates found")