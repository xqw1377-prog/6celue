#!/usr/bin/env python3
"""summarize_new_aggregate.py — 对比 24 币 parity 新旧配置聚合指标"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
v = json.loads((ROOT / "outputs/scan_parity_verify.json").read_text(encoding="utf-8"))
base_all = json.loads((ROOT / "outputs/baseline_clean.json").read_text(encoding="utf-8"))

coins = [c for c in base_all if c in v]
tot_old_n = tot_new_n = 0
tot_old_R = tot_new_R = 0.0
wr_old_sum = wr_new_sum = 0.0
ann_old_sum = ann_new_sum = 0.0
n_coins = 0
for c in coins:
    b = base_all[c]
    ver = v[c]
    if ver["verdict"] in ("PASS", "STRONG"):
        m = ver["parity_metrics"]
        new_n, new_wr, new_R, new_ann = m["n_trades"], m["wr"], m["total_R"], m["ann_pct"]
    else:
        new_n, new_wr, new_R, new_ann = b["n_trades"], b["wr"], b["total_R"], b["ann_pct"]
    tot_old_n += b["n_trades"]; tot_new_n += new_n
    tot_old_R += b["total_R"]; tot_new_R += new_R
    wr_old_sum += b["wr"]; wr_new_sum += new_wr
    ann_old_sum += b["ann_pct"]; ann_new_sum += new_ann
    n_coins += 1

print(f"coins: {n_coins}")
print(f"total trades : {tot_old_n} -> {tot_new_n}  ({(tot_new_n/tot_old_n-1)*100:+.1f}%)")
print(f"total R      : {tot_old_R:.0f} -> {tot_new_R:.0f}  ({(tot_new_R/tot_old_R-1)*100:+.1f}%)")
print(f"mean WR      : {wr_old_sum/n_coins*100:.1f}% -> {wr_new_sum/n_coins*100:.1f}%")
print(f"mean ann     : {ann_old_sum/n_coins:.0f}% -> {ann_new_sum/n_coins:.0f}%")
