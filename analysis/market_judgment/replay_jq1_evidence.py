"""JQ1 evidence replay. Shadow only."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from engine.market_judgment_shadow.evidence_ledger import build_evidence_ledger
from engine.market_judgment_shadow.level_classifier import classify_level


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("evidence_json", nargs="?")
    args = p.parse_args()
    if not args.evidence_json:
        print(json.dumps({"step": "JQ1", "composite_score": False, "grants_entry_permission": False}, indent=2))
        return
    inp = json.loads(Path(args.evidence_json).read_text(encoding="utf-8"))
    ledger = build_evidence_ledger(inp, as_of_ms=int(inp.get("as_of_ms") or 0))
    hint = classify_level(ledger)
    print(json.dumps({"ledger": ledger.to_dict(), "hint": hint, "grants_entry_permission": False}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
