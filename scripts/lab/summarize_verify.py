#!/usr/bin/env python3
"""summarize_verify.py — 汇总 parity 验证报告"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
d = json.loads((ROOT / "outputs/scan_parity_verify.json").read_text(encoding="utf-8"))

n_pass = 0
for k in sorted(d):
    v = d[k]
    vd = v["verdict"]
    if vd in ("PASS", "STRONG"):
        n_pass += 1
        m = v["parity_metrics"]
        b = v["baseline"]
        print(
            f"{k:8s} {vd:6s} | n {b['n_trades']}->{m['n_trades']} | "
            f"WR {b['wr']*100:.1f}%->{m['wr']*100:.1f}% | "
            f"R {b['total_R']:.1f}->{m['total_R']:.1f} | ann {m['ann_pct']:.0f}% | "
            f"dd {m.get('dd_pct')}% maxCL {m.get('max_cl')}"
        )
    elif vd == "FAIL":
        print(f"{k:8s} FAIL   | {'; '.join(v.get('reasons') or [])}")
    elif vd == "SKIP":
        print(f"{k:8s} SKIP   | {v.get('why','')}")
    else:
        print(f"{k:8s} {vd:6s} | {v.get('error','')}")

print(f"\n[DONE] {n_pass} pass / {len(d)} total")
