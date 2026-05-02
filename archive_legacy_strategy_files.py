from __future__ import annotations

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STRATEGY_DIR = ROOT / "config" / "strategies"
ARCHIVE_DIR = ROOT / "config" / "strategies_archive" / "underscore_legacy"


def main() -> None:
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    moved = 0
    skipped = 0

    for legacy_path in sorted(STRATEGY_DIR.glob("*_02_golden.json")):
        coin = legacy_path.stem.replace("_02_golden", "")
        preferred_path = STRATEGY_DIR / f"{coin}02_golden.json"
        if not preferred_path.exists():
            print(f"[SKIP] {legacy_path.name}: preferred file missing ({preferred_path.name})")
            skipped += 1
            continue

        target_path = ARCHIVE_DIR / legacy_path.name
        if target_path.exists():
            target_path.unlink()
        shutil.move(str(legacy_path), str(target_path))
        print(f"[ARCHIVE] {legacy_path.name} -> {target_path}")
        moved += 1

    print(f"Done. moved={moved}, skipped={skipped}, archive_dir={ARCHIVE_DIR}")


if __name__ == "__main__":
    main()
