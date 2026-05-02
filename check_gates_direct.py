from run_24_dc_baseline_gate import BASELINE, check_gates
from run_v5 import load_data, run_coin
from engine.backtest import precompute

coins = ["AVAX", "BCH", "SOL", "BTC", "AAVE", "HYPE", "ENA", "OP", "BNB"]
for coin in coins:
    b = BASELINE[coin]
    df = load_data(coin)
    ind = precompute(df)
    m = run_coin(coin, verbose=False, precomputed=(df, ind))
    if m:
        ok, fails = check_gates(coin, m, b)
        print(f"{coin}: WR={m.get('wr',0)*100:.2f}% PF={m.get('pf',0):.2f} CL={m.get('max_cl',0)} DD={m.get('dd_pct',0):.2f}% ann={m.get('ann_pct',0):.1f}% r_dd={m.get('r_dd',0):.1f} | ok={ok} fails={fails}")
    else:
        print(f"{coin}: NO RESULT")