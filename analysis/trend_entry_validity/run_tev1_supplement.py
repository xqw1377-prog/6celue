"""Run any manifest windows missing tev1/t0_t4/d1 outputs; then final report."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "trend_entry_validity_tev1_20260918"
PY = sys.executable


def have(prefix: str, label: str) -> bool:
    p = OUT / f"{prefix}_{label.lower()}.json"
    return p.exists() and p.stat().st_size > 300


def main() -> None:
    subprocess.run([PY, "analysis/trend_entry_validity/select_tev1_windows.py"], cwd=str(ROOT), check=True)
    manifest = json.loads((OUT / "tev1_window_manifest.json").read_text(encoding="utf-8"))
    jobs: list[tuple[str, str, str, str]] = [("DEV_TODAY", "2026-09-18T00:00", "2026-09-18T18:30", "rest")]
    for cls, ws in manifest.get("windows", {}).items():
        for w in ws:
            jobs.append((f"CTRL_{cls}_{w['start'][:10]}", w["start"], w["end"], "parquet"))

    for label, start, end, src in jobs:
        if not have("tev1", label):
            subprocess.run(
                [PY, "analysis/trend_entry_validity/run_tev1_reachability.py",
                 "--start", start, "--end", end, "--label", label, "--source", src],
                cwd=str(ROOT), check=True,
            )
        if not have("t0_t4", label):
            subprocess.run(
                [PY, "analysis/trend_entry_validity/timeline_t0_t4.py",
                 "--start", start, "--end", end, "--label", label.lower(), "--source", src],
                cwd=str(ROOT), check=True,
            )
        if not have("d1", label):
            subprocess.run(
                [PY, "analysis/trend_entry_validity/run_d1_structures.py",
                 "--start", start, "--end", end, "--label", label.lower()],
                cwd=str(ROOT), check=True,
            )

    subprocess.run([PY, "analysis/trend_entry_validity/run_tev1_final_report.py"], cwd=str(ROOT), check=True)


if __name__ == "__main__":
    main()
