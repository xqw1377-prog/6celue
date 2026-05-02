"""Summarize per-coin 4y baseline JSON: strict pass + heuristic 'better direction' buckets.

Reads outputs like outputs/4y_baseline_per_coin/baseline_*.json produced by the baseline runner.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def dir_better(metric: str, actual: float, expected: float) -> bool | None:
    if metric in ("wr_pct", "pf", "ann_pct", "r_dd"):
        return actual > expected
    if metric == "dd_pct":
        return actual < expected
    if metric == "max_cl":
        return actual < expected
    return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("json_path", type=Path)
    args = ap.parse_args()

    d: dict[str, Any] = json.loads(args.json_path.read_text(encoding="utf-8"))
    res: list[dict[str, Any]] = d["results"]

    pass_coins = sorted(r["coin"] for r in res if r.get("all_passed"))
    fail_one: list[str] = []
    all_better: list[str] = []
    all_worse: list[str] = []
    mixed: list[str] = []

    for r in res:
        if r.get("all_passed"):
            continue
        fails = [(k, v) for k, v in r["checks"].items() if not v["passed"]]
        if len(fails) == 1:
            fail_one.append(r["coin"])

        bet: list[str] = []
        worse: list[str] = []
        for k, v in fails:
            db = dir_better(k, float(v["actual"]), float(v["expected"]))
            if db is True:
                bet.append(k)
            elif db is False:
                worse.append(k)

        if not bet and worse:
            all_worse.append(r["coin"])
        elif not worse and bet:
            all_better.append(r["coin"])
        else:
            mixed.append(r["coin"])

    print("file:", args.json_path)
    print("tolerances:", d.get("tolerances"))
    print("n_total:", len(res), "strict_pass:", len(pass_coins), "strict_fail:", len(res) - len(pass_coins))
    print("strict_pass_coins:", ", ".join(pass_coins))
    print("fail_exactly_one_check:", ", ".join(sorted(fail_one)), f"({len(fail_one)})")
    print("fail_all_directions_better:", ", ".join(sorted(all_better)), f"({len(all_better)})")
    print("fail_all_directions_worse:", ", ".join(sorted(all_worse)), f"({len(all_worse)})")
    print("fail_mixed_directions:", ", ".join(sorted(mixed)), f"({len(mixed)})")


if __name__ == "__main__":
    main()
