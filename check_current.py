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

def load_config(c):
    with open(f'config/strategies/{COIN_MAP[c][0]}', encoding='utf-8') as f:
        return json.load(f)

def load_data(c):
    return pl.read_parquet(f'data/{COIN_MAP[c][1]}')

results = []

for coin in ['BTC', 'ETH', 'SOL', 'BNB', 'DOGE', 'XRP']:
    cfg = load_config(coin)
    sig = cfg['signal']
    df = load_data(coin)
    ind = precompute(df)
    n_bars = len(df)
    years = n_bars / (365.25 * 24 * 20)

    omega_low = sig['omega_range'][0]
    omega_high = sig['omega_range'][1]
    edge_thr = sig['edge_threshold']
    use_kf = sig['kappa_direction_filter']
    vol_max = sig['volume_ratio_max']
    
    exits = cfg.get('exit_rules') or cfg.get('exit') or {}
    atr_sl = exits.get('atr_sl_multiplier', 12.0)
    trail = exits.get('trailing_step', 0.5)
    max_rr = exits.get('max_rr', 4.0)
    cooldown = exits.get('cooldown_bars', 3)
    confirm = exits.get('confirm_bars', 1)

    sig_r, sig_s = gen_signals(
        ind['omega'], ind['is_event'], ind['vol_ratio'],
        ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
        ind['c'], omega_low, omega_high, vol_max, edge_thr, use_kf,
    )

    prs = bt_v4(
        ind['h'], ind['lo'], ind['c'], ind['o'],
        sig_r, sig_s, atr_sl, 60, trail, max_rr,
        cooldown, confirm, 960, 0.0006,
    )
    m = calc_metrics(prs, years, 0.05)
    
    results.append({
        'coin': coin,
        'atr': atr_sl, 'trail': trail, 'max_rr': max_rr, 'cooldown': cooldown, 'confirm': confirm,
        'n_yr': m['n_yr'], 'ann': m['ann_pct'], 'dd': m['dd_pct'], 
        'wr': m['wr']*100, 'max_cl': m['max_cl'], 'r_dd': m['r_dd']
    })

print("Coin | ATR | Trail | MaxRR | CD | CF | N/yr | Ann% | DD% | WR% | MaxCL | R/DD")
print("-" * 70)
for r in results:
    print(f"{r['coin']:4} | {r['atr']:3.0f} | {r['trail']:.1f} | {r['max_rr']:.0f} | {r['cooldown']:2.0f} | {r['confirm']:2.0f} | {r['n_yr']:5.1f} | {r['ann']:6.1f} | {r['dd']:4.1f} | {r['wr']:5.1f} | {r['max_cl']:5.0f} | {r['r_dd']:5.1f}")