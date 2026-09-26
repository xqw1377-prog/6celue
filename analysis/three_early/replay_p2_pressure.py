"""Run P2 causal pressure replay; diagnostic output only."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from engine.three_early_shadow.p2_replay import replay_market_checkpoints


def _as_of_ms(value: str) -> int:
    raw = str(value).strip()
    if raw.isdigit():
        return int(raw)
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp() * 1000)


def main() -> None:
    parser = argparse.ArgumentParser(description="P2 daily/4H pressure replay (no permissions)")
    parser.add_argument(
        "--as-of",
        action="append",
        required=True,
        help="UTC ISO timestamp or epoch milliseconds; may be repeated",
    )
    parser.add_argument("--output", type=Path, help="Optional diagnostic JSON output path")
    args = parser.parse_args()
    snapshots = replay_market_checkpoints([_as_of_ms(value) for value in args.as_of])
    payload = {
        "replay_contract": "P2_PRESSURE_LEDGER_ONLY",
        "three_early_capability": "NOT_YET_EVALUATED",
        "chase_block_2054": "NOT_YET_EVALUATED",
        "paper": "HOLD",
        "live": "DENIED",
        "snapshots": [snapshot.to_dict() for snapshot in snapshots],
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
