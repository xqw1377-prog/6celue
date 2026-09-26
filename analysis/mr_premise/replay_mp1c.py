"""MP1-C real corpus build. Completeness only. Does not run MP1R or gates."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from engine.mr_premise_shadow.mp1_corpus import build_mp1c_corpus

OUT = Path("analysis") / "mr_premise_mp1c_20260912"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out-dir", default=str(OUT))
    args = p.parse_args()
    audit = build_mp1c_corpus(out_dir=args.out_dir)
    print(json.dumps(audit, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
