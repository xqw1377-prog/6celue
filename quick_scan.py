import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics_compound

coin = 'TIA'
df = pl.read_parquet(f'data/{coin.lower()}_futures_3m_4y.parquet')
ind = precompute(df)
years = len(df) / (365.25 * 24 * 20)

configs = [
    # Try with higher cooldown
    (1.0, 5.0, 0.005, 0.4, 14.0, 0.2, 5.0, 20, 2),
    (1.0, 5.0, 0.005, 0.4, 14.0, 0.2, 5.0, 20, 3),
    (1.0, 5.0, 0.005, 0.4, 14.0, 0.2, 5.0, 25, 2),
    (1.0, 5.0, 0.005, 0.4, 14.0, 0.2, 5.0, 25, 3),
    # Different omega
    (1.2, 5.0, 0.005, 0.4, 14.0, 0.2, 5.0, 20, 2),
    (1.2, 5.0, 0.005, 0.4, 14.0, 0.2, 5.0, 25, 3),
    (1.4, 5.0, 0.005, 0.4, 14.0, 0.2, 5.0, 25, 3),
    # Try without kappa but higher cd
    (1.6, 5.0, 0.007, 0.6, 12.0, 0.2, 4.0, 20, 1, False),
    (1.6, 5.0, 0.007, 0.6, 12.0, 0.2, 4.0, 25, 1, False),
    (1.4, 5.0, 0.007, 0.5, 12.0, 0.2, 5.0, 20, 2, False),
    (1.4, 5.0, 0.007, 0.5, 12.0, 0.2, 5.0, 25, 2, False),
    # Higher ATR
    (1.0, 5.0, 0.005, 0.4, 16.0, 0.2, 5.0, 20, 2),
    (1.0, 5.0, 0.005, 0.4, 18.0, 0.2, 5.0, 20, 2),
    (1.2, 5.0, 0.005, 0.4, 16.0, 0.2, 5.0, 25, 3),
]

print("=== TIA Optimization v2 ===")
best = None
for p in configs:
    use_kappa = p[9] if len(p) > 9 else True
    
    ol, oh, edge, vol_max, atr, trail, max_rr, cd, cf = p[:9]
    sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], ol, oh, vol_max, edge, use_kappa, False, 25.0)
    prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, atr, 60, trail, max_rr, cd, cf, 960, 0.0006)
    m = calc_metrics_compound(prs, years, 0.05)
    print(f'omega=[{ol},{oh}] edge={edge} atr={atr} trail={trail} max_rr={max_rr} cd={cd} cf={cf} kappa={use_kappa}')
    print(f'  WR={m["wr"]*100:.1f}% PF={m["pf"]:.2f} CL={m["max_cl"]} DD={m["max_dd_pct"]:.1f}%')
    # Target: WR >= 75%, CL <= 4
    if m['max_cl'] <= 4:
        if best is None or (m['wr'] > best[0]['wr']) or (m['wr'] == best[0]['wr'] and m['pf'] > best[0]['pf']):
            best = (m, p)

print()
if best:
    m, p = best
    print(f'BEST (CL<=4): WR={m["wr"]*100:.1f}% PF={m["pf"]:.2f} CL={m["max_cl"]} DD={m["max_dd_pct"]:.1f}%')
    print(f'  Params: omega=[{p[0]},{p[1]}] edge={p[2]} atr={p[4]} cd={p[7]} cf={p[8]} kappa={p[9] if len(p) > 9 else True}')