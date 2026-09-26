"""Build 24-coin daily profiles into research_state only (read-only state_live)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from strategy_research.iqta_maps.daily_profiles.build import build_daily_profiles
from strategy_research.iqta_maps.isolation import write_research_json


def main() -> int:
    ap = argparse.ArgumentParser(description="Module 05 daily profiles (research output only)")
    ap.add_argument("--state-dir", default=str(ROOT / "state_live"), help="Read-only")
    ap.add_argument("--account-scope", default="live_demo")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()

    snap = build_daily_profiles(
        state_dir=Path(args.state_dir),
        account_scope=str(args.account_scope),
    )
    print(json.dumps(snap, ensure_ascii=False, indent=2))
    if args.write:
        day = str(snap.get("research_day") or "unknown")
        write_research_json(f"daily_profiles/profiles_{day}.json", snap)
        latest = write_research_json("daily_profiles/latest.json", snap)
        print(f"wrote {latest}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
