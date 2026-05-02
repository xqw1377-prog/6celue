from run_24_dc_baseline_gate import BASELINE, check_gates
from run_v5 import load_data, run_coin
from engine.backtest import precompute
from scripts.gate_run24_vs_original_frozen import _load_cutoffs, _truncate_df
from pathlib import Path

cutoffs = _load_cutoffs(Path("docs/baselines/run24_baseline_20260424_014733.json"))

for coin in ["AVAX", "BCH", "SOL", "BTC", "AAVE", "HYPE", "ENA", "OP", "BNB"]:
    b = BASELINE[coin]
    mx = cutoffs.get(coin)
    df_full = load_data(coin)
    df_frozen = _truncate_df(df_full, mx)
    ind_frozen = precompute(df_frozen)
    years_frozen = float(df_frozen["timestamp"].max() - df_frozen["timestamp"].min()) / (365.25*24*3600*1000)
    m_frozen = run_coin(coin, verbose=False, precomputed=(df_frozen, ind_frozen))
    ok_fr, fails_fr = check_gates(coin, m_frozen, b)

    ind_full = precompute(df_full)
    years_full = float(df_full["timestamp"].max() - df_full["timestamp"].min()) / (365.25*24*3600*1000)
    m_full = run_coin(coin, verbose=False, precomputed=(df_full, ind_full))
    ok_fl, fails_fl = check_gates(coin, m_full, b)

    print(f"=== {coin} ===")
    print(f"  frozen (yrs={years_frozen:.2f}): WR={m_frozen['wr']*100:.2f}% PF={m_frozen['pf']:.2f} CL={m_frozen['max_cl']} DD={m_frozen['dd_pct']:.2f}% Ann={m_frozen['ann_pct']:.1f}% ok={ok_fr} | fails={fails_fr}")
    print(f"  full   (yrs={years_full:.2f}): WR={m_full['wr']*100:.2f}% PF={m_full['pf']:.2f} CL={m_full['max_cl']} DD={m_full['dd_pct']:.2f}% Ann={m_full['ann_pct']:.1f}% ok={ok_fl} | fails={fails_fl}")
    print(f"  baseline: WR={b['wr']:.2f}% PF={b['pf']:.2f} CL={b['cl']} DD={b['dd']:.1f}% Ann={b['ann']:.1f}%")