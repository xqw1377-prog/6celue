from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _num(d: dict[str, Any], k: str) -> float:
    try:
        return float(d.get(k) or 0.0)
    except Exception:
        return 0.0


def main() -> None:
    p = argparse.ArgumentParser(description="Validate parity gate report against CI policy")
    p.add_argument("--report", default="docs/baselines/live_vs_offline_autocheck_exec.json")
    p.add_argument("--require-input-hash-100", action="store_true", help="require input_hash_match_rate_pct == 100 if present")
    p.add_argument("--strict-linked-must-equal-comparable", action="store_true", help="require strict_linked_matched equals comparable exchange trades")
    p.add_argument("--max-unmatched-strict", type=int, default=0, help="max allowed strict_unmatched_exchange_trades")
    args = p.parse_args()

    rp = Path(args.report)
    if not rp.exists():
        print(json.dumps({"ok": False, "error": f"report not found: {rp}"}, ensure_ascii=False, indent=2))
        raise SystemExit(2)
    try:
        doc = json.loads(rp.read_text(encoding="utf-8"))
    except Exception as e:
        print(json.dumps({"ok": False, "error": f"invalid json: {e}"}, ensure_ascii=False, indent=2))
        raise SystemExit(2)

    s = doc.get("summary") or {}
    errors: list[str] = []

    strict_linked = int(_num(s, "strict_linked_matched"))
    strict_unmatched = int(_num(s, "strict_unmatched_exchange_trades"))
    ex_total = int(_num(s, "exchange_truth_total_in_window"))
    ex_filtered = int(_num(s, "exchange_trades_filtered_non_comparable"))
    ex_comparable = max(0, ex_total - ex_filtered)
    input_hash = s.get("input_hash_match_rate_pct")

    if strict_unmatched > int(args.max_unmatched_strict):
        errors.append(
            f"strict_unmatched_exchange_trades={strict_unmatched} > allowed={int(args.max_unmatched_strict)}"
        )

    if bool(args.strict_linked_must_equal_comparable):
        if strict_linked != ex_comparable:
            errors.append(
                f"strict_linked_matched={strict_linked} != comparable_exchange_trades={ex_comparable}"
            )

    if bool(args.require_input_hash_100) and input_hash is not None:
        try:
            if float(input_hash) < 100.0:
                errors.append(f"input_hash_match_rate_pct={input_hash} < 100")
        except Exception:
            errors.append(f"input_hash_match_rate_pct is not numeric: {input_hash}")

    out = {
        "ok": len(errors) == 0,
        "report": str(rp),
        "summary": {
            "strict_linked_matched": strict_linked,
            "strict_unmatched_exchange_trades": strict_unmatched,
            "exchange_truth_total_in_window": ex_total,
            "exchange_trades_filtered_non_comparable": ex_filtered,
            "comparable_exchange_trades": ex_comparable,
            "input_hash_match_rate_pct": input_hash,
        },
        "errors": errors,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

