#!/usr/bin/env python3
import argparse
import json
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def run(cmd: list[str]) -> None:
    p = subprocess.run(cmd, cwd=ROOT)
    if p.returncode != 0:
        raise SystemExit(p.returncode)


def parse_iso_utc(s: str) -> datetime:
    t = str(s).strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    return datetime.fromisoformat(t)


def main() -> int:
    ap = argparse.ArgumentParser(description="Parity Daily Gate (coverage + strict linked)")
    ap.add_argument("--hours", type=float, default=24.0)
    ap.add_argument("--window-start-utc", type=str, default="")
    ap.add_argument("--window-end-utc", type=str, default="")
    ap.add_argument("--state", type=str, default="")
    ap.add_argument("--linked-rate-threshold", type=float, default=99.5)
    ap.add_argument("--strict-linked-rate-threshold", type=float, default=100.0)
    ap.add_argument("--invalid-rate-threshold", type=float, default=0.0)
    ap.add_argument("--match-lookback-seconds", type=float, default=72 * 3600.0)
    ap.add_argument("--skip-data-sync", action="store_true")
    args = ap.parse_args()

    now = datetime.now(tz=timezone.utc)
    if args.window_start_utc and args.window_end_utc:
        w0 = parse_iso_utc(args.window_start_utc)
        w1 = parse_iso_utc(args.window_end_utc)
    else:
        w1 = now
        w0 = now - timedelta(hours=float(args.hours))

    ts = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_dir = ROOT / "docs" / "baselines" / "parity_daily"
    out_dir.mkdir(parents=True, exist_ok=True)

    data_sync_out = out_dir / f"data_sync_{ts}.json"
    state_snapshot = out_dir / f"state_snapshot_{ts}.json"
    state_migrated = out_dir / f"state_snapshot_{ts}_migrated.json"
    coverage_out = out_dir / f"coverage_{ts}.json"
    strict_out = out_dir / f"strict_linked_{ts}.json"
    summary_out = out_dir / f"summary_{ts}.json"

    if not args.skip_data_sync:
        run(["python", "scripts/sync_backtest_data_daily.py", "--out", str(data_sync_out)])

    state_path = Path(args.state).resolve() if args.state else (ROOT / "state_live" / "state.json")
    if not state_path.exists():
        raise SystemExit(f"state file not found: {state_path}")
    shutil.copy2(state_path, state_snapshot)
    shutil.copy2(state_snapshot, state_migrated)

    run(
        [
            "python",
            "scripts/migrate_state_parity_fields.py",
            "--state",
            str(state_migrated),
            "--window-start-utc",
            w0.isoformat(),
            "--window-end-utc",
            w1.isoformat(),
            "--match-lookback-seconds",
            str(float(args.match_lookback_seconds)),
            "--apply",
        ]
    )
    run(
        [
            "python",
            "scripts/report_parity_coverage.py",
            "--state",
            str(state_migrated),
            "--window-start-utc",
            w0.isoformat(),
            "--window-end-utc",
            w1.isoformat(),
            "--out",
            str(coverage_out),
        ]
    )
    run(
        [
            "python",
            "scripts/strict_linked_parity_report.py",
            "--state",
            str(state_migrated),
            "--window-start-utc",
            w0.isoformat(),
            "--window-end-utc",
            w1.isoformat(),
            "--out",
            str(strict_out),
        ]
    )

    cov = json.loads(coverage_out.read_text(encoding="utf-8"))
    st = json.loads(strict_out.read_text(encoding="utf-8"))
    linked_rate = float(cov["summary"]["linked_rate_pct"])
    invalid_rate = float(cov["summary"]["invalid_rate_pct"])
    strict_linked_rate = float(st["summary"]["strict_linked_rate_pct"])
    dup_lifecycle = int(st["summary"]["duplicate_lifecycle_rows"])

    summary = {
        "generated_at_utc": now.isoformat(),
        "window_start_utc": w0.isoformat(),
        "window_end_utc": w1.isoformat(),
        "state_path": str(state_path),
        "state_snapshot": str(state_snapshot),
        "state_snapshot_migrated": str(state_migrated),
        "linked_rate_pct": linked_rate,
        "invalid_rate_pct": invalid_rate,
        "strict_linked_rate_pct": strict_linked_rate,
        "duplicate_lifecycle_rows": dup_lifecycle,
        "linked_rate_threshold": float(args.linked_rate_threshold),
        "invalid_rate_threshold": float(args.invalid_rate_threshold),
        "strict_linked_rate_threshold": float(args.strict_linked_rate_threshold),
        "match_lookback_seconds": float(args.match_lookback_seconds),
        "coverage_report": str(coverage_out),
        "strict_report": str(strict_out),
    }
    summary_out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    failed = False
    if linked_rate < float(args.linked_rate_threshold):
        failed = True
    if invalid_rate > float(args.invalid_rate_threshold):
        failed = True
    if strict_linked_rate < float(args.strict_linked_rate_threshold):
        failed = True
    if dup_lifecycle > 0:
        failed = True

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
