#!/usr/bin/env python3
"""diag_no_opens.py — 诊断"几十小时无开仓"：近40h成交/平仓时间线。"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
recs = [json.loads(l) for l in (ROOT / "state_live/trades.jsonl").read_text(encoding="utf-8", errors="replace").strip().splitlines()]
now = time.time()


def fmt(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%m-%d %H:%M") if t else "-"


recent = [r for r in recs if (r.get("opened_at") or 0) > now - 40 * 3600 or (r.get("closed_at") or 0) > now - 40 * 3600]
print("近40h有动作的记录:", len(recent))
for r in sorted(recent, key=lambda x: x.get("closed_at") or x.get("opened_at") or 0):
    o, c = r.get("opened_at"), r.get("closed_at")
    print(f"{r.get('symbol'):12s} {r.get('side',''):5s} {r.get('signal_type',''):14s} open={fmt(o)} close={fmt(c)} {r.get('outcome','')} R={r.get('pnl_r')}")

# 当前未平仓（有 opened 无 closed，或 closed=0）
open_now = [r for r in recs if r.get("opened_at") and not r.get("closed_at")]
print("\n文件中疑似未平仓:", len(open_now))
for r in open_now[-10:]:
    print(f"  {r.get('symbol'):12s} {r.get('side',''):5s} open={fmt(r.get('opened_at'))}")
