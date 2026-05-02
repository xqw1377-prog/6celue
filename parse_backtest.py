import json
import sys

try:
    with open("docs/baselines/run24_4y_backtest_v1_1.json", encoding="utf-8") as f:
        content = f.read()
    
    # Find JSON starting from {
    start = content.find("{")
    if start < 0:
        print("No JSON found in file")
        sys.exit(1)
    
    d = json.loads(content[start:])
    
    print("=" * 80)
    print("24 COINS 4-YEAR BACKTEST RESULTS")
    print("=" * 80)
    
    results = []
    for coin, v in d.items():
        if isinstance(v, dict) and "n_trades" in v:
            n = v.get("n_trades", 0)
            wr = v.get("wr", 0) * 100
            pf = v.get("pf", 0)
            cl = v.get("max_cl", 0)
            dd = v.get("dd_pct", 0)
            ann = v.get("ann_pct", 0)
            r_dd = v.get("r_dd", 0)
            results.append({
                "coin": coin, 
                "n": n, "wr": wr, "pf": pf, "cl": cl, 
                "dd": dd, "ann": ann, "r_dd": r_dd
            })
    
    # Sort by ann_pct descending
    results.sort(key=lambda x: -x["ann"])
    
    print(f"\n{'Coin':<10} {'n':>6} {'WR%':>7} {'PF':>7} {'CL':>4} {'DD%':>6} {'Ann%':>8} {'R/DD':>8}")
    print("-" * 60)
    for r in results:
        print(f"{r['coin']:<10} {r['n']:>6} {r['wr']:>7.2f} {r['pf']:>7.2f} {r['cl']:>4} {r['dd']:>6.1f} {r['ann']:>8.1f} {r['r_dd']:>8.1f}")
    
    # Summary
    total_trades = sum(r["n"] for r in results)
    avg_wr = sum(r["wr"] for r in results) / len(results)
    avg_ann = sum(r["ann"] for r in results) / len(results)
    
    print(f"\n{'TOTAL':<10} {total_trades:>6} {avg_wr:>7.2f}")
    
except Exception as e:
    print(f"Error: {e}")
    import traceback
    traceback.print_exc()