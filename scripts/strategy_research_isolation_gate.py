"""Write R0 isolation gate report into research_state only."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from strategy_research.iqta_maps.isolation import write_research_json
from strategy_research.iqta_maps.isolation_audit import (
    build_isolation_gate_report,
    protected_file_hashes,
)


def main() -> int:
    ap = argparse.ArgumentParser(description="Module 05 isolation gate (research output only)")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--start-hashes", default="", help="Optional JSON of protected hashes at round start")
    args = ap.parse_args()

    start = None
    if str(args.start_hashes or "").strip():
        p = Path(args.start_hashes)
        start = json.loads(p.read_text(encoding="utf-8"))
    current = protected_file_hashes()
    report = build_isolation_gate_report(start_hashes=start, end_hashes=current)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.write:
        out = write_research_json("r0/isolation_gate_latest.json", report)
        print(f"wrote {out}", file=sys.stderr)
    return 0 if (
        report.get("live_import_research_ok")
        and report.get("research_import_execution_ok")
        and report.get("import_idle_ok")
        and report.get("protected_hashes_match")
    ) else 2


if __name__ == "__main__":
    raise SystemExit(main())
