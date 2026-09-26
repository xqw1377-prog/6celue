"""Placeholder: JQ0 label builder. Labels never enter live snapshots."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from engine.market_judgment_shadow.truth_contract import label_forward_horizons, load_jq0_prereg


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("bars_json", nargs="?")
    p.add_argument("--as-of-ms", type=int, default=0)
    args = p.parse_args()
    prereg = load_jq0_prereg()
    if not args.bars_json:
        print(json.dumps({"step": "JQ0", "forward_labels": "OFFLINE_ONLY", "prereg_version": prereg["version"]}, indent=2))
        return
    bars = json.loads(Path(args.bars_json).read_text(encoding="utf-8"))
    labels = label_forward_horizons(bars, as_of_ms=args.as_of_ms, prereg=prereg)
    print(json.dumps({k: v.to_dict() for k, v in labels.items()}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
