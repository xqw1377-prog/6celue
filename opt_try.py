import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics_compound
import random

def test_coin(coin):
    df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    
    targets = {
        'ORDI': {'wr': 75.7, 'pf': 10.34, 'cl': 5, 'dd': 5.2},
        'RENDER': {'wr': 74.5, 'pf': 7.45, 'cl': 4, 'dd': 7.7},
        'TIA': {'wr': 76.1, 'pf': 5.18, 'cl': 4, 'dd': 7.2},
        'OP': {'wr': 76.0, 'pf': 7.00, 'cl': 4, 'dd': 10.1},
    }
    tgt = targets[coin]
    
    random.seed(42)
    test_configs = []
    for _ in range(500):
        ol = random.choice([0.8, 1.0, 1.2, 1.4, 1.6, 1.8, 2.0])
        oh = random.choice([4.0, 5.0, 6.0, 7.0, 8.0])
        edge = random.choice([0.004, 0.005, 0.006, 0.007, 0.008])
        vol_max = random.choice([0.3, 0.4, 0.5, 0.6])
        atr = random.choice([10, 12, 14, 15, 16, 18])
        trail = random.choice([0.15, 0.2, 0.25])
        max_rr = random.choice([3.0, 4.0, 5.0, 6.0])
        cd = random.choice([5, 8, 10, 12, 15])
        cf = random.choice([1, 2, 3])
        use_kappa = random.choice([False, True])
        use_adx = random.choice([False, True])
        test_configs.append((ol, oh, edge, vol_max, atr, trail, max_rr, cd, cf, use_kappa, use_adx))
    
    best = None
    best_score = -999
    
    for p in test_configs:
        ol, oh, edge, vol_max, atr, trail, max_rr, cd, cf, use_kappa, use_adx = p
        sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], ol, oh, vol_max, edge, use_kappa, use_adx, 25.0)
        if len(sr) < 60: continue
        prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, atr, 60, trail, max_rr, cd, cf, 960, 0.0006)
        if len(prs) < 60: continue
        m = calc_metrics_compound(prs, years, 0.05)
        if not m: continue
        
        wr_imp = (m['wr']*100 - tgt['wr'])
        pf_imp = (m['pf'] - tgt['pf'])
        cl_imp = (tgt['cl'] - m['max_cl'])
        dd_imp = (tgt['dd'] - m['max_dd_pct'])
        
        score = wr_imp * 3 + pf_imp * 0.5 + cl_imp * 2 + dd_imp * 0.3
        
        if score > best_score and m['wr'] >= 0.735 and m['pf'] > 3:
            best_score = score
            best = (m, p)
    
    return best, tgt

for coin in ['ORDI', 'RENDER', 'TIA', 'OP']:
    result, tgt = test_coin(coin)
    print(f"\n{coin} (target: WR>{tgt['wr']}% PF>{tgt['pf']} CL<={tgt['cl']} DD<{tgt['dd']}%):")
    if result:
        m, p = result
        print(f"  BEST: WR={m['wr']*100:.1f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['max_dd_pct']:.1f}%")
        print(f"  Params: omega=[{p[0]},{p[1]}] edge={p[2]} atr={p[4]} trail={p[5]} max_rr={p[6]} cd={p[7]} cf={p[8]} kappa={p[9]} adx={p[10]}")
    else:
        print(f"  No better solution found")