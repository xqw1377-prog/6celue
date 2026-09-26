"""JQ2A L3 timing evaluator. Does not retune L3. Does not grant authority."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from engine.market_judgment_shadow.jq2_descriptive import describe_five_level
from engine.market_judgment_shadow.jq2_l3_timing import ProcessCase, evaluate_jq2a
from engine.market_judgment_shadow.snapshot import DecisionSnapshot


def _load_cases(path: Path) -> list[ProcessCase]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    cases = []
    for row in raw.get("cases") or []:
        snaps = [DecisionSnapshot(**s) if isinstance(s, dict) else s for s in row.get("snapshots") or []]
        cases.append(
            ProcessCase(
                market_episode_id=str(row.get("market_episode_id") or ""),
                macro_regime_id=str(row.get("macro_regime_id") or ""),
                scenario=str(row.get("scenario") or ""),
                split=str(row.get("split") or "DEV_TRAIN"),
                snapshots=snaps,
                counter_mr=row.get("counter_mr") or [],
                p0_guard_on_ms=row.get("p0_guard_on_ms"),
                p0_guard_side=row.get("p0_guard_side"),
                jq0_30m=str(row.get("jq0_30m") or ""),
                jq0_2h=str(row.get("jq0_2h") or ""),
                expected_side=str(row.get("expected_side") or ""),
            )
        )
    return cases


def main() -> None:
    p = argparse.ArgumentParser(description="JQ2A L3 timing. Descriptive action table only.")
    p.add_argument("cases_json", nargs="?", help="JSON with cases[]. Not a live router.")
    args = p.parse_args()
    if not args.cases_json:
        print(json.dumps({
            "jq2_step": "JQ2A_L3_TIMING",
            "jq2b": "DESCRIPTIVE_ONLY",
            "jq3": "HOLD",
            "jq5": "HOLD",
            "live_authority": "P0_ONLY",
            "retune_l3": False,
            "usage": "python -m analysis.market_judgment.evaluate_jq2_l3 cases.json",
        }, ensure_ascii=False, indent=2))
        return
    cases = _load_cases(Path(args.cases_json))
    out = evaluate_jq2a(cases)
    snaps = [s for c in cases for s in c.snapshots]
    out["jq2b_descriptive"] = describe_five_level(snaps)
    print(json.dumps({k: v for k, v in out.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
