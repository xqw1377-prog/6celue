"""Manifest-backed pipeline completeness (not exit-code alone)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "trend_entry_validity_tev1_20260918"
PREREG_VERSION = json.loads(
    (ROOT / "tests/fixtures/trend_entry_validity/tev1_preregistration.json").read_text(encoding="utf-8")
)["version"]


def _sha256(path: Path) -> str:
    if not path.exists() or path.stat().st_size == 0:
        return ""
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()[:16]


def expected_window_jobs(manifest: dict) -> list[dict[str, Any]]:
    jobs = [{
        "label": "DEV_TODAY",
        "start": "2026-09-18T00:00",
        "end": "2026-09-18T18:30",
        "class": "DEVELOPMENT_SAMPLE",
    }]
    for cls, ws in manifest.get("windows", {}).items():
        for w in ws:
            jobs.append({
                "label": f"CTRL_{cls}_{w['start'][:10]}",
                "start": w["start"],
                "end": w["end"],
                "class": cls,
                "start_ms": w.get("start_ms"),
                "end_ms": w.get("end_ms"),
            })
    return jobs


def _artifact(label: str, prefix: str) -> Path:
    return OUT / f"{prefix}_{label.lower()}.json"


def validate_pipeline(manifest: dict) -> dict[str, Any]:
    jobs = expected_window_jobs(manifest)
    sep_ms = int(manifest.get("min_separation_days", 30)) * 86400 * 1000
    overlaps: list[str] = []
    ctrl = [j for j in jobs if j["label"].startswith("CTRL_")]
    for i, a in enumerate(ctrl):
        for b in ctrl[i + 1:]:
            if a.get("start_ms") and b.get("start_ms"):
                if abs(int(a["start_ms"]) - int(b["start_ms"])) < sep_ms:
                    overlaps.append(f"{a['label']}~{b['label']}")

    gaps: list[dict[str, Any]] = []
    windows_ok: list[dict[str, Any]] = []
    d1_total_rows = 0
    d3_rows_expected = 0

    for job in jobs:
        label = job["label"]
        tev = _artifact(label, "tev1")
        d1 = _artifact(label, "d1")
        t04 = _artifact(label, "t0_t4")
        entry: dict[str, Any] = {
            "label": label,
            "class": job["class"],
            "window": {"start": job["start"], "end": job["end"]},
            "prereg_version": PREREG_VERSION,
            "artifacts": {},
        }
        missing = []
        for name, path in (("tev1", tev), ("d1", d1), ("t0_t4", t04)):
            if not path.exists() or path.stat().st_size < 200:
                missing.append(name)
            else:
                entry["artifacts"][name] = {
                    "path": path.name,
                    "sha256_16": _sha256(path),
                    "bytes": path.stat().st_size,
                }
        if missing:
            gaps.append({"label": label, "missing": missing, "status": "INCOMPLETE"})
            continue
        try:
            d1j = json.loads(d1.read_text(encoding="utf-8"))
            d1_n = len(d1j.get("rows", []))
            d1_total_rows += d1_n
            d3_rows_expected += d1_n
            entry["d1_row_count"] = d1_n
        except Exception:
            gaps.append({"label": label, "missing": ["d1_parse"], "status": "INCOMPLETE"})
            continue
        entry["status"] = "COMPLETE"
        windows_ok.append(entry)

    d3_path = OUT / "d3_offline_counterfactual_candidates.jsonl"
    d3_n = 0
    if d3_path.exists():
        d3_n = sum(1 for _ in d3_path.open(encoding="utf-8"))
    conservation = d3_n == d1_total_rows if d1_total_rows > 0 else None

    complete = (
        len(gaps) == 0
        and len(windows_ok) == len(jobs)
        and not overlaps
        and conservation is True
    )

    return {
        "expected_windows": len(jobs),
        "complete_windows": len(windows_ok),
        "gaps": gaps,
        "supplement_gaps_zero": len(gaps) == 0,
        "process_overlap_violations": overlaps,
        "rule_version": PREREG_VERSION,
        "d1_rows_total": d1_total_rows,
        "d3_rows": d3_n,
        "row_conservation_d1_to_d3": conservation,
        "pipeline_complete": complete,
        "windows": windows_ok,
    }
