"""Run full TEV1 + D1 + D2 + D3 offline pipeline (no production changes)."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "trend_entry_validity_tev1_20260918"
PY = sys.executable


def run(cmd: list[str], label: str) -> None:
    print(f"\n>>> {label}\n    {' '.join(cmd)}", flush=True)
    subprocess.run(cmd, cwd=str(ROOT), check=True)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)

    run([PY, "analysis/trend_entry_validity/select_tev1_windows.py"], "select control windows")

    manifest = json.loads((OUT / "tev1_window_manifest.json").read_text(encoding="utf-8"))
    windows: list[tuple[str, str, str, str]] = [
        ("DEV_TODAY", "2026-09-18T00:00", "2026-09-18T18:30", "rest"),
    ]
    for cls, ws in manifest.get("windows", {}).items():
        for w in ws:
            windows.append((f"CTRL_{cls}_{w['start'][:10]}", w["start"], w["end"], "parquet"))

    for label, start, end, src in windows:
        tev_out = OUT / f"tev1_{label.lower()}.json"
        if tev_out.exists() and tev_out.stat().st_size > 500:
            print(f"skip existing TEV1 {label} -> {tev_out.name}", flush=True)
        else:
            run(
                [PY, "analysis/trend_entry_validity/run_tev1_reachability.py",
                 "--start", start, "--end", end, "--label", label, "--source", src],
                f"TEV1 {label}",
            )
        run(
            [PY, "analysis/trend_entry_validity/timeline_t0_t4.py",
             "--start", start, "--end", end, "--label", label.lower(), "--source", src],
            f"T0-T4 {label}",
        )
        run(
            [PY, "analysis/trend_entry_validity/run_d1_structures.py",
             "--start", start, "--end", end, "--label", label.lower()],
            f"D1 {label}",
        )

    run([PY, "analysis/trend_entry_validity/run_tev1_final_report.py"], "final report + offline counterfactual candidates")
    print("\n=== PIPELINE COMPLETE ===", flush=True)


if __name__ == "__main__":
    main()
