"""MP1R real diagnostic. No MP2. No live. No gates."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from engine.mr_premise_shadow.mp1_diagnose import run_mp1r

OUT = Path("analysis") / "mr_premise_mp1r_20260912"
CORPUS = Path("analysis") / "mr_premise_mp1c_20260912"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--corpus", default=str(CORPUS))
    p.add_argument("--out-dir", default=str(OUT))
    p.add_argument("--skip-earliness", action="store_true")
    args = p.parse_args()
    audit = run_mp1r(corpus_dir=args.corpus, out_dir=args.out_dir, with_earliness=not args.skip_earliness)
    print(json.dumps(audit, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
