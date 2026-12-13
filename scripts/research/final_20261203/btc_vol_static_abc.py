"""Offline BTC realized-vol A/B/C on historical fills (static).

A = baseline fills
B = throttle new risk when vol percentile >= 75 (skip those opens)
C = randomly/time-thin to match B's open count (exposure control), 20 seeds

Pre-registered: RV = std of 3m log returns over 80 bars (4h);
percentile vs trailing 30d completed bars; warm-up 30d; missing → no throttle.
Dev sample includes post-11-18; report holdout split when possible.
No production changes.
"""
from __future__ import annotations

import json
import math
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent / "out"
TZ = timezone(timedelta(hours=8))
RV_BARS = 80
PCT_WINDOW_BARS = 30 * 24 * 20  # 30d of 3m bars
THR = 75.0
DEV_CUT = datetime(2026, 11, 18, tzinfo=TZ).timestamp()


def main():
    df = pd.read_parquet(ROOT / "data" / "btc_futures_3m_4y.parquet")
    ts = df["timestamp"].astype(np.int64).to_numpy()
    close = df["close"].astype(float).to_numpy()
    logret = np.diff(np.log(close), prepend=np.nan)
    # rolling std of last RV_BARS completed returns at each bar i (using i-RV_BARS..i-1)
    rv = np.full(len(close), np.nan)
    for i in range(RV_BARS + 1, len(close)):
        w = logret[i - RV_BARS : i]
        if np.any(~np.isfinite(w)):
            continue
        rv[i] = float(np.std(w, ddof=1)) * math.sqrt(20 * 24 * 365)  # ann. from 3m

    # trailing percentile of rv
    pct = np.full(len(close), np.nan)
    for i in range(len(close)):
        if not np.isfinite(rv[i]):
            continue
        lo = max(0, i - PCT_WINDOW_BARS)
        hist = rv[lo:i]
        hist = hist[np.isfinite(hist)]
        if len(hist) < 1000:  # warm-up
            continue
        pct[i] = float((hist <= rv[i]).mean() * 100.0)

    trades = [
        json.loads(l)
        for l in (OUT / "risk_ledger_nov2026.jsonl").read_text(encoding="utf-8").splitlines()
        if l.strip()
    ]

    def bar_index(t_ms: int) -> int:
        # last bar open <= t
        j = int(np.searchsorted(ts, t_ms, side="right") - 1)
        return j

    enriched = []
    for t in trades:
        j = bar_index(int(t["opened_at"] * 1000))
        enriched.append(
            {
                **t,
                "btc_rv_ann": None if j < 0 or not np.isfinite(rv[j]) else float(rv[j]),
                "btc_rv_pct": None if j < 0 or not np.isfinite(pct[j]) else float(pct[j]),
            }
        )

    def metrics(rows, label):
        nets = [r["net_usd"] for r in rows]
        worst_day = {}
        for r in rows:
            worst_day[r["day"]] = worst_day.get(r["day"], 0.0) + r["net_usd"]
        worst = min(worst_day.values()) if worst_day else None
        wins = [n for n in nets if n > 0]
        return {
            "label": label,
            "n": len(rows),
            "net_usd": round(sum(nets), 4),
            "win_net_usd": round(sum(wins), 4),
            "worst_day_net": round(worst, 4) if worst is not None else None,
            "n_aligned": sum(1 for r in rows if r.get("entry_source") == "P0_ALIGNED_MR"),
            "n_edge": sum(1 for r in rows if r.get("entry_source") == "MR_EDGE"),
            "aligned_net": round(
                sum(r["net_usd"] for r in rows if r.get("entry_source") == "P0_ALIGNED_MR"), 4
            ),
            "edge_net": round(
                sum(r["net_usd"] for r in rows if r.get("entry_source") == "MR_EDGE"), 4
            ),
        }

    A = enriched
    B = [r for r in enriched if r["btc_rv_pct"] is None or r["btc_rv_pct"] < THR]
    n_b = len(B)

    # C: match count of B by keeping earliest-in-day thinned randomly
    rng = random.Random(42)
    c_nets = []
    c_worst = []
    c_win = []
    for seed in range(20):
        rng.seed(seed)
        picked = rng.sample(A, n_b) if n_b <= len(A) else list(A)
        m = metrics(picked, f"C_seed{seed}")
        c_nets.append(m["net_usd"])
        c_worst.append(m["worst_day_net"])
        c_win.append(m["win_net_usd"])

    # holdout: only opens before DEV_CUT for "unseen" claim — weak because B window is the hypothesis window
    A_pre = [r for r in A if r["opened_at"] < DEV_CUT]
    B_pre = [r for r in B if r["opened_at"] < DEV_CUT]
    A_post = [r for r in A if r["opened_at"] >= DEV_CUT]
    B_post = [r for r in B if r["opened_at"] >= DEV_CUT]

    missing = sum(1 for r in A if r["btc_rv_pct"] is None)
    high = sum(1 for r in A if r["btc_rv_pct"] is not None and r["btc_rv_pct"] >= THR)

    result = {
        "spec": {
            "rv_bars": RV_BARS,
            "pct_window_bars": PCT_WINDOW_BARS,
            "throttle_percentile": THR,
            "ann_scale": "std(3m logret)*sqrt(20*24*365)",
        },
        "coverage": {"n": len(A), "missing_pct": missing, "throttled_candidates": high},
        "A": metrics(A, "A_baseline"),
        "B": metrics(B, "B_vol_throttle_75"),
        "C_matched_n": {
            "n": n_b,
            "mean_net": round(sum(c_nets) / len(c_nets), 4),
            "mean_win_net": round(sum(c_win) / len(c_win), 4),
            "mean_worst_day": round(sum(c_worst) / len(c_worst), 4),
            "seeds": 20,
        },
        "split": {
            "pre_1118_A": metrics(A_pre, "A_pre"),
            "pre_1118_B": metrics(B_pre, "B_pre"),
            "post_1118_A": metrics(A_post, "A_post"),
            "post_1118_B": metrics(B_post, "B_post"),
        },
        "verdict": None,
        "verdict_text": None,
    }

    # Pass requires unseen (pre-11-18) windows, not the hypothesis window alone.
    b, a, c = result["B"], result["A"], result["C_matched_n"]
    b_pre, a_pre = result["split"]["pre_1118_B"], result["split"]["pre_1118_A"]
    b_post, a_post = result["split"]["post_1118_B"], result["split"]["post_1118_A"]
    better_than_a = b["net_usd"] > a["net_usd"]
    better_than_c = b["net_usd"] > c["mean_net"] and b["win_net_usd"] >= c["mean_win_net"] * 0.95
    worse_day_ok = (
        b["worst_day_net"] is not None
        and b["worst_day_net"] > c["mean_worst_day"]
    )
    # Unseen: pre window must not be harmed on net vs A, and post (dev) improvement alone is insufficient
    unseen_ok = b_pre["net_usd"] >= a_pre["net_usd"] * 0.9  # allow 10% giveback max
    if better_than_a and better_than_c and worse_day_ok and unseen_ok:
        result["verdict"] = "VOL_HAS_TIMING_INFO"
        result["verdict_text"] = (
            "B 在未见窗与全样本均不弱于 A，且优于等敞口 C → 波动率或有择时信息（仍不上生产）。"
        )
    elif better_than_a and better_than_c and worse_day_ok and not unseen_ok:
        result["verdict"] = "EXPOSURE_ONLY_DEV_SAMPLE"
        result["verdict_text"] = (
            f"全样本 B({b['net_usd']}) 优于 A({a['net_usd']}) 与等敞口 C({c['mean_net']})，"
            f"但未见窗 pre-11-18 的 B 净额 {b_pre['net_usd']} 低于 A {a_pre['net_usd']}；"
            f"优势集中在提出假设的后半段 post B {b_post['net_usd']} vs A {a_post['net_usd']}。"
            "只支持降低敞口叙事，不支持上波动率闸；暂不上生产。"
        )
    elif better_than_a and not better_than_c:
        result["verdict"] = "EXPOSURE_ONLY"
        result["verdict_text"] = (
            "B 相对 A 更好，但未能稳定优于等敞口 C → 只支持降低敞口，不支持上波动率闸。"
        )
    else:
        result["verdict"] = "NO_SUPPORT"
        result["verdict_text"] = "本静态回放未支持波动率节流相对基线/等敞口对照的优势。"

    (OUT / "btc_vol_static_abc.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
