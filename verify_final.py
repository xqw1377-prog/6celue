import polars as pl
from engine.backtest import bt_v4, gen_signals, precompute, calc_metrics_compound

print("Testing final params...")

# ORDI
df = pl.read_parquet('data/ordi_futures_3m_4y.parquet')
ind = precompute(df)
years = len(df) / (365.25 * 24 * 20)
sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], 1.0, 999.0, 0.5, 0.005, False, False, 25.0)
prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, 15.0, 60, 0.2, 4.0, 15, 2, 960, 0.0006)
m = calc_metrics_compound(prs, years, 0.05)
print(f"ORDI: WR={m['wr']*100:.1f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['max_dd_pct']:.1f}%")

# ENA
df = pl.read_parquet('data/ena_futures_3m_4y.parquet')
ind = precompute(df)
years = len(df) / (365.25 * 24 * 20)
sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], 1.6, 5.0, 0.3, 0.005, False, False, 25.0)
prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, 15.0, 60, 0.2, 4.0, 3, 1, 960, 0.0006)
m = calc_metrics_compound(prs, years, 0.05)
print(f"ENA: WR={m['wr']*100:.1f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['max_dd_pct']:.1f}%")

# RENDER - new DD optimized
df = pl.read_parquet('data/render_futures_3m_4y.parquet')
ind = precompute(df)
years = len(df) / (365.25 * 24 * 20)
sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], 1.0, 999.0, 0.6, 0.01, False, False, 25.0)
prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, 12.0, 60, 0.2, 3.0, 25, 1, 960, 0.0006)
m = calc_metrics_compound(prs, years, 0.05)
print(f"RENDER: WR={m['wr']*100:.1f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['max_dd_pct']:.1f}%")

# TIA - new DD optimized
df = pl.read_parquet('data/tia_futures_3m_4y.parquet')
ind = precompute(df)
years = len(df) / (365.25 * 24 * 20)
sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], 1.6, 5.0, 0.6, 0.007, True, False, 25.0)
prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, 20.0, 60, 0.2, 3.0, 10, 1, 960, 0.0006)
m = calc_metrics_compound(prs, years, 0.05)
print(f"TIA: WR={m['wr']*100:.1f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['max_dd_pct']:.1f}%")

# HYPE
df = pl.read_parquet('data/hype_futures_3m_4y.parquet')
ind = precompute(df)
years = len(df) / (365.25 * 24 * 20)
sr, ss = gen_signals(ind['omega'], ind['is_event'], ind['vol_ratio'], ind['h_max_4h'], ind['l_min_4h'], ind['kappa_mom5'], ind['c'], ind['adx'], ind['pdi'], ind['mdi'], 1.4, 5.0, 0.6, 0.005, False, False, 25.0)
prs = bt_v4(ind['h'], ind['lo'], ind['c'], ind['o'], sr, ss, 15.0, 60, 0.2, 4.0, 15, 2, 960, 0.0006)
m = calc_metrics_compound(prs, years, 0.05)
print(f"HYPE: WR={m['wr']*100:.1f}% PF={m['pf']:.2f} CL={m['max_cl']} DD={m['max_dd_pct']:.1f}%")