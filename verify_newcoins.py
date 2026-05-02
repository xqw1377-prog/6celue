import json
import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics_compound

coins = ['HYPE', 'ORDI', 'TIA', 'ENA', 'RENDER']
for coin in coins:
    cfg = json.load(open(f'config/strategies/{coin.lower()}02_golden.json'))
    df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
    ind = precompute(df)
    years = len(df) / (365.25 * 24 * 20)
    sig = cfg['signal']
    ex = cfg['exit_rules']
    sr, ss = gen_signals(
        ind['omega'], ind['is_event'], ind['vol_ratio'],
        ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'],
        ind['c'], ind['adx'], ind['pdi'], ind['mdi'],
        sig['omega_range'][0], sig['omega_range'][1],
        sig['volume_ratio_max'], sig['edge_threshold'],
        sig['kappa_direction_filter'], sig.get('adx_filter', False),
        sig.get('adx_threshold', 25)
    )
    prs = bt_v4(
        ind['h'], ind['lo'], ind['c'], ind['o'],
        sr, ss,
        ex['atr_sl_multiplier'], 60, ex['trailing_step'],
        ex['max_rr'], ex['cooldown_bars'], ex['confirm_bars'],
        ex['max_hold_bars'], 0.0006
    )
    m = calc_metrics_compound(prs, years, 0.05)
    print(f"{coin}: WR={m['wr']*100:.1f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['max_dd_pct']:.1f}%")