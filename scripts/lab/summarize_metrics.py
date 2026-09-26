"""汇总基线/扫描结果 JSON"""
import json
import statistics as st
import sys

path = sys.argv[1] if len(sys.argv) > 1 else "outputs/baseline_all_2y.json"
raw = None
for enc in ("utf-8-sig", "utf-16", "utf-8"):
    try:
        raw = open(path, encoding=enc).read()
        break
    except (UnicodeDecodeError, UnicodeError):
        continue
assert raw is not None, f"cannot decode {path}"
try:
    d = json.loads(raw)
except json.JSONDecodeError:
    s = raw.index("{")
    d = json.loads(raw[s:])

rows = [(c, m) for c, m in d.items() if isinstance(m, dict) and "wr" in m]
rows.sort(key=lambda x: -x[1]["ann_pct"])
print(f"{'coin':>6} | {'n/yr':>6} | {'ann%':>8} | {'WR%':>6} | {'PF':>5} | {'DD%':>5} | {'avgR':>6} | {'MaxCL':>5}")
for c, m in rows:
    print(
        f"{c:>6} | {m['n_yr']:>6.1f} | {m['ann_pct']:>7.1f}% | {m['wr']*100:>5.1f}% | "
        f"{m['pf']:>5.2f} | {m['dd_pct']:>5.1f}% | {m['avg_R']:>6.3f} | {m['max_cl']:>5}"
    )
print("---")
print(
    "coins=%d total_trades=%d | avg_ann=%.1f%% avg_WR=%.1f%% avg_PF=%.2f avg_DD=%.1f%% avg_avgR=%.4f"
    % (
        len(rows),
        sum(m["n_trades"] for _, m in rows),
        st.mean(m["ann_pct"] for _, m in rows),
        st.mean(m["wr"] * 100 for _, m in rows),
        st.mean(m["pf"] for _, m in rows),
        st.mean(m["dd_pct"] for _, m in rows),
        st.mean(m["avg_R"] for _, m in rows),
    )
)
