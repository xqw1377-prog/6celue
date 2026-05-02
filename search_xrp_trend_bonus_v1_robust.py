from __future__ import annotations

import argparse
import itertools
import json
import random
from pathlib import Path

from run_trend_bonus_v1_backtest import (
    ROOT,
    apply_draft_profile_overrides,
    load_draft_profiles,
    run_coin,
)


def _score_window(dm: dict, exec_n: int) -> float:
    ann = float(dm.get("ann_pct", 0.0))
    dd = float(dm.get("dd_pct", 0.0))
    return ann - 0.5 * dd + 0.01 * min(exec_n, 50)


def _delta_m_to_b(res: dict) -> dict:
    m = res["master"]
    b = res["bonus"]
    return {
        "ann_pct": round(float(b["ann_pct"]) - float(m["ann_pct"]), 1),
        "dd_pct": round(float(b["dd_pct"]) - float(m["dd_pct"]), 1),
        "r_dd": round(float(b["r_dd"]) - float(m["r_dd"]), 2),
        "wr_pct": round((float(b["wr"]) - float(m["wr"])) * 100.0, 1),
    }


def _trend_exec(res: dict) -> int:
    return int(res.get("counts", {}).get("bonus_trend_executed", 0))


def _tail_eval(coin_params: dict, tail_bars: int) -> dict:
    r = run_coin("XRP", coin_params, tail_bars)
    return {
        "tail_bars": int(tail_bars),
        "delta_m_to_b": _delta_m_to_b(r),
        "trend_exec": _trend_exec(r),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="XRP Trend Bonus V1 稳健性搜索 (offline-only)")
    ap.add_argument("--draft-profile-file", type=str, default="config/drafts/trend_bonus_v1_coin_profiles.json")
    ap.add_argument("--max-evals", type=int, default=180)
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--tail-bars", nargs="+", type=int, default=[50000, 80000])
    ap.add_argument("--min-tail-trend-exec", type=int, default=10)
    ap.add_argument("--require-full-pass", type=int, choices=[0, 1], default=1)
    args = ap.parse_args()

    random.seed(int(args.seed))

    draft_profiles = load_draft_profiles(args.draft_profile_file)
    base_params = {
        "ENTRY_MODE": "pullback",
        "ADX_ENTER": 25.0,
        "ADX_EXIT": 20.0,
        "TOUCH_EPS": 0.35,
        "TOUCH_M": 8,
        "TOUCH_K": 5,
        "BIAS_ENTER": 0.02,
        "BIAS_EXIT": 0.01,
        "BREAK_BPS": 0.0,
        "CONFIRM_BPS": 0.0003,
        "RETEST_WINDOW": 24,
        "RETEST_BPS": 0.0002,
        "RECLAIM_BPS": 0.0004,
        "VOL_TREND_MIN": 0.8,
        "VOL_TREND_MAX": 8.0,
        "MIN_GAP_BARS": 80,
        "TREND_DI": 1,
        "BAR_POS_MIN": 0.55,
        "TREND_MAX_HOLD": 2160,
        "REV_FAIL_BARS": 3,
        "REV_FAIL_R": 0.0,
        "REV_FAIL_ATR": 0.2,
        "REV_FAIL_ON_FLIP": 1,
        "REV_FAIL_NEEDS_TREND": 1,
        "REV_FAIL_MODE": 1,
        "STRICT_REV_BLOCK": 1,
        "SLOPE_THR": 0.0002,
    }
    base_coin_params = apply_draft_profile_overrides(base_params, draft_profiles, "XRP")

    grid = {
        "ADX_ENTER": [25.0, 28.0, 30.0, 32.0],
        "BIAS_ENTER": [0.02, 0.025, 0.03],
        "TOUCH_K": [5, 6, 7],
        "VOL_TREND_MIN": [0.8, 0.9, 1.0, 1.1],
        "MIN_GAP_BARS": [80, 120, 160],
        "BAR_POS_MIN": [0.55, 0.58, 0.60],
        "RECLAIM_BPS": [0.0004, 0.0005, 0.0006],
        "RETEST_BPS": [0.0002, 0.00025, 0.0003],
    }

    keys = list(grid.keys())
    all_choices = list(itertools.product(*[grid[k] for k in keys]))
    random.shuffle(all_choices)
    all_choices = all_choices[: max(1, int(args.max_evals))]

    full_gate = (
        draft_profiles.get("global_rules", {}).get("candidate_promotion_gate", {})
        if isinstance(draft_profiles, dict)
        else {}
    )
    min_full_ann = 0.0
    max_full_dd = 0.5
    min_full_exec = 20
    try:
        gate = json.loads((ROOT / args.draft_profile_file).read_text(encoding="utf-8")).get("global_rules", {}).get("candidate_promotion_gate", {})
        min_full_ann = float(gate.get("min_delta_m_to_b_ann_pct", 0.0))
        max_full_dd = float(gate.get("max_delta_m_to_b_dd_pct", 0.5))
        min_full_exec = int(gate.get("min_trend_exec", 20))
    except Exception:
        pass

    results = []
    for vals in all_choices:
        coin_params = dict(base_coin_params)
        for k, v in zip(keys, vals):
            coin_params[k] = v

        tail_rows = []
        ok_tail = True
        s = 0.0
        for tb in args.tail_bars:
            te = _tail_eval(coin_params, int(tb))
            dm = te["delta_m_to_b"]
            exec_n = int(te["trend_exec"])
            tail_rows.append(te)
            if exec_n < int(args.min_tail_trend_exec):
                ok_tail = False
            s += _score_window(dm, exec_n)

        if not ok_tail:
            continue

        full_ok = True
        full_dm = None
        full_exec = None
        if int(args.require_full_pass) == 1:
            full_r = run_coin("XRP", coin_params, 0)
            full_dm = _delta_m_to_b(full_r)
            full_exec = _trend_exec(full_r)
            if float(full_dm["ann_pct"]) < float(min_full_ann):
                full_ok = False
            if float(full_dm["dd_pct"]) > float(max_full_dd):
                full_ok = False
            if int(full_exec) < int(min_full_exec):
                full_ok = False
        if not full_ok:
            continue

        results.append(
            {
                "score": round(s, 4),
                "params": {k: coin_params[k] for k in keys},
                "tail": tail_rows,
                "full": {"delta_m_to_b": full_dm, "trend_exec": full_exec} if full_dm is not None else None,
            }
        )

    results.sort(key=lambda x: float(x["score"]), reverse=True)
    topn = results[: max(1, int(args.top))]
    print(json.dumps(topn, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

