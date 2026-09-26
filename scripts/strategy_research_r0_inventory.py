"""R0 read-only inventory. Does not import engine.live.agent or touch trading."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from strategy_research.iqta_maps.ingest.inventory import build_r0_inventory
from strategy_research.iqta_maps.isolation import write_research_json


def main() -> int:
    ap = argparse.ArgumentParser(description="Module 05 R0 read-only inventory")
    ap.add_argument("--state-dir", default=str(ROOT / "state_live"), help="Read-only live export dir")
    ap.add_argument("--write", action="store_true", help="Write report under research_state/ only")
    args = ap.parse_args()

    report = build_r0_inventory(state_dir=Path(args.state_dir))
    print(json.dumps(report, ensure_ascii=False, indent=2))

    if args.write:
        out_path = write_research_json("r0/inventory_latest.json", report)
        print(f"wrote {out_path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
