"""
每日策略链 vs 实盘 真实数据反向验证

每天（建议 UTC 00:30）跑一次，覆盖**前一个完整 UTC 日** [yesterday_00:00, today_00:00)。

按 docs/STRATEGY_CHAIN_CONTRACT.md §2 / §6 执行：

  Track A（有录制）：
    - 输入 = outputs/live_input_recording/<yesterday>/*.jsonl
    - Acceptance：strict_linked_matched_total == strict_comparable_exchange_total
                  且 strict_unmatched_exchange_total == 0
                  且 strict_unmatched_offline_total == 0
                  且 mismatch_outcome_total == 0
    - 失败 → 写 alert + exit 1

  Track B（无录制 / fallback，诊断模式）：
    - 输入 = parquet snapshot（自动 capture）
    - **不**做 strict 1:1 acceptance，只跑统计对账
    - 任何 strict mismatch 都视为"数据物理限制"，仅记录不告警

输出：
  docs/baselines/daily_verify/<DATE>_<track>_{compare,precision,input_hash,summary}.json
  docs/baselines/daily_verify/latest.json   （仪表盘读这个）
  outputs/alerts/strategy_chain_drift_<DATE>.json （仅 Track A FAIL 时写）

退出码：
  0 - PASS（Track A 全绿 OR Track B 跑完无异常）
  1 - Track A FAIL（strict acceptance 不满足）
  2 - Track A 模式被强制要求但录制缺失 / 不完整
  3 - 进程异常（找不到脚本 / replay feed 损坏 等）
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
DAILY_DIR = ROOT / "docs" / "baselines" / "daily_verify"
ALERTS_DIR = ROOT / "outputs" / "alerts"
RECORDING_DIR = ROOT / "outputs" / "live_input_recording"


def _yesterday_utc_window() -> tuple[str, str, str]:
    """Return (start_iso, end_iso, date_label) for [yesterday 00:00, today 00:00) UTC."""
    today_utc = datetime.now(tz=timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday_utc = today_utc - timedelta(days=1)
    return (
        yesterday_utc.isoformat(),
        today_utc.isoformat(),
        yesterday_utc.strftime("%Y-%m-%d"),
    )


def _detect_recording(date_label: str, *, min_files: int = 8) -> Optional[Path]:
    """
    Return the recording dir for `date_label` (UTC date) if it has at least `min_files`
    *.jsonl files (one per symbol). Otherwise None.
    """
    rec_dir = RECORDING_DIR / date_label
    if not rec_dir.exists() or not rec_dir.is_dir():
        return None
    files = [p for p in rec_dir.glob("*.jsonl") if p.is_file() and p.stat().st_size > 0]
    if len(files) >= int(min_files):
        return rec_dir
    return None


def _run(cmd: list[str], *, env_extra: Optional[dict[str, str]] = None, dry_run: bool = False) -> int:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if env_extra:
        env.update(env_extra)
    print(f"[daily-verify] $ {' '.join(cmd)}", flush=True)
    if dry_run:
        return 0
    p = subprocess.run(cmd, cwd=str(ROOT), env=env)
    return int(p.returncode)


def _load_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Daily strategy_chain vs live verification")
    ap.add_argument(
        "--window-start-utc", default="",
        help="Override start (ISO8601). Default: yesterday 00:00 UTC."
    )
    ap.add_argument(
        "--window-end-utc", default="",
        help="Override end (ISO8601). Default: today 00:00 UTC."
    )
    ap.add_argument(
        "--snapshot-dir", default="",
        help="Override snapshot dir. Default: auto-detect Track A recording, else capture parquet snapshot."
    )
    ap.add_argument(
        "--require-track-a", action="store_true",
        help="If recording missing/incomplete, exit 2 (do NOT fall back to Track B)."
    )
    ap.add_argument(
        "--max-delta-sec", type=float, default=720.0,
        help="precision_diff exit-time matching threshold (s)."
    )
    ap.add_argument(
        "--retention-days", type=int, default=90,
        help="Delete daily JSONs older than N days from docs/baselines/daily_verify/"
    )
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if args.window_start_utc and args.window_end_utc:
        ws = str(args.window_start_utc).strip()
        we = str(args.window_end_utc).strip()
        try:
            date_label = datetime.fromisoformat(ws.replace("Z", "+00:00")).strftime("%Y-%m-%d")
        except Exception:
            date_label = ws[:10]
    else:
        ws, we, date_label = _yesterday_utc_window()

    DAILY_DIR.mkdir(parents=True, exist_ok=True)

    # --- Track resolution ---
    snapshot_dir = str(args.snapshot_dir or "").strip()
    track = "B"  # default diagnostic
    if not snapshot_dir:
        rec = _detect_recording(date_label)
        if rec is not None:
            snapshot_dir = str(rec.resolve())
            track = "A"
        elif args.require_track_a:
            payload = {
                "date": date_label,
                "track": "A_required_but_missing",
                "passed": False,
                "exit_code": 2,
                "reason": f"No recording at {RECORDING_DIR / date_label}",
            }
            _write_json(DAILY_DIR / f"{date_label}_A_summary.json", payload)
            _write_json(DAILY_DIR / "latest.json", payload)
            print(f"[daily-verify] FATAL: --require-track-a but no recording at {RECORDING_DIR / date_label}", flush=True)
            return 2
        else:
            # Track B: auto-capture parquet snapshot via run_consistency_acceptance's helper
            snapshot_dir = str(ROOT / "outputs" / "live_feed_snapshots" / f"daily_{date_label}_snapshot")

    prefix = f"daily_{date_label}_{track}"
    out_compare = DAILY_DIR / f"{prefix}_compare.json"
    out_precision = DAILY_DIR / f"{prefix}_precision.json"
    out_input_hash = DAILY_DIR / f"{prefix}_input_hash.json"
    out_summary = DAILY_DIR / f"{prefix}_summary.json"

    # --- Run consistency acceptance pipeline ---
    cmd = [
        sys.executable,
        str(ROOT / "scripts" / "run_consistency_acceptance.py"),
        "--window-start-utc", ws,
        "--window-end-utc", we,
        "--out-prefix", prefix,
        "--max-delta-sec", str(float(args.max_delta_sec)),
        "--snapshot-dir", snapshot_dir,
    ]
    rc = _run(cmd, dry_run=bool(args.dry_run))
    if rc not in (0, 1):
        # 1 means accept failed (compare/precision exit non-zero); we still want to aggregate
        payload = {
            "date": date_label,
            "track": track,
            "window_start_utc": ws,
            "window_end_utc": we,
            "snapshot_dir": snapshot_dir,
            "passed": False,
            "exit_code": 3,
            "reason": f"sub-pipeline exited {rc}",
        }
        _write_json(out_summary, payload)
        _write_json(DAILY_DIR / "latest.json", payload)
        return 3

    # --- Aggregate ---
    # run_consistency_acceptance writes out files into docs/baselines/<prefix>_*; relocate them to daily_verify/
    src_compare = ROOT / "docs" / "baselines" / f"{prefix}_compare.json"
    src_precision = ROOT / "docs" / "baselines" / f"{prefix}_precision.json"
    src_input_hash = ROOT / "docs" / "baselines" / f"{prefix}_input_hash.json"
    for src, dst in (
        (src_compare, out_compare),
        (src_precision, out_precision),
        (src_input_hash, out_input_hash),
    ):
        try:
            if src.exists() and src.resolve() != dst.resolve():
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
        except Exception as e:
            print(f"[daily-verify] WARN: relocate {src.name} failed: {e}", flush=True)

    h = _load_json(out_input_hash)
    c = _load_json(out_compare)
    p = _load_json(out_precision)

    cmp_rows = c.get("rows") or []
    strict_linked_matched = sum(int((r.get("match_stats") or {}).get("strict_linked_matched") or 0) for r in cmp_rows)
    strict_unmatched_exchange = sum(int((r.get("match_stats") or {}).get("strict_unmatched_exchange") or 0) for r in cmp_rows)
    strict_unmatched_offline = sum(int((r.get("match_stats") or {}).get("strict_unmatched_offline") or 0) for r in cmp_rows)
    exchange_missing_strict_link = sum(
        int((r.get("match_stats") or {}).get("exchange_trades_missing_strict_link") or 0) for r in cmp_rows
    )
    matched_total = sum(int((r.get("match_stats") or {}).get("matched") or 0) for r in cmp_rows)

    pp_rows = p.get("per_coin") or []
    off_total = sum(int(r.get("offline_trades") or 0) for r in pp_rows)
    live_total = sum(int(r.get("live_exchange_truth_trades") or r.get("live_trades") or 0) for r in pp_rows)
    mismatch_total = sum(int(r.get("mismatch_outcome") or 0) for r in pp_rows)

    input_hash_pct = float(h.get("input_hash_match_rate_pct") or 0.0)

    if track == "A":
        passed = (
            input_hash_pct >= 100.0
            and exchange_missing_strict_link == 0
            and strict_unmatched_exchange == 0
            and strict_unmatched_offline == 0
            and mismatch_total == 0
        )
        exit_code = 0 if passed else 1
    else:
        # Track B: 不做 strict acceptance；只要管线无异常就算 OK
        passed = True
        exit_code = 0

    summary = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "date": date_label,
        "track": track,
        "window_start_utc": ws,
        "window_end_utc": we,
        "snapshot_dir": snapshot_dir,
        "passed": bool(passed),
        "exit_code": int(exit_code),
        "input_hash_match_rate_pct": input_hash_pct,
        "strict_linked_matched_total": int(strict_linked_matched),
        "strict_unmatched_exchange_total": int(strict_unmatched_exchange),
        "strict_unmatched_offline_total": int(strict_unmatched_offline),
        "exchange_trades_missing_strict_link_total": int(exchange_missing_strict_link),
        "time_window_paired_matched_total": int(matched_total),
        "offline_trades_total": int(off_total),
        "live_exchange_trades_total": int(live_total),
        "mismatch_outcome_total": int(mismatch_total),
        "compare_path": str(out_compare),
        "precision_path": str(out_precision),
        "input_hash_path": str(out_input_hash),
        "track_b_note": (
            None if track == "A"
            else "Track B (no recording) — 仅诊断；strict mismatch 视为数据物理限制，不计入 acceptance"
        ),
    }
    _write_json(out_summary, summary)
    _write_json(DAILY_DIR / "latest.json", summary)

    # Track A fail → alert
    if track == "A" and not passed:
        ALERTS_DIR.mkdir(parents=True, exist_ok=True)
        alert_path = ALERTS_DIR / f"strategy_chain_drift_{date_label}.json"
        _write_json(alert_path, {
            "alert_kind": "STRATEGY_CHAIN_DRIFT",
            "severity": "high",
            "summary": summary,
            "next_actions": [
                "1) Open compare json, sort by reason_counter delta",
                "2) Bucket: gate-order / threshold / state-machine / bar-ts / fill / live-only-event",
                "3) Fix only in engine/strategy_chain.py + engine/trader.py",
                "4) Re-run scripts/run_daily_strategy_chain_verification.py until PASS",
            ],
        })
        print(f"[daily-verify] ALERT written: {alert_path}", flush=True)

    # Retention
    try:
        cutoff = datetime.now(tz=timezone.utc) - timedelta(days=int(args.retention_days))
        for f in DAILY_DIR.glob("daily_*.json"):
            try:
                # name: daily_YYYY-MM-DD_<track>_*.json
                ymd = f.name.split("_")[1]
                d = datetime.strptime(ymd, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                if d < cutoff:
                    f.unlink(missing_ok=True)
            except Exception:
                continue
    except Exception:
        pass

    print(f"[daily-verify] track={track} passed={passed} exit={exit_code}", flush=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return int(exit_code)


if __name__ == "__main__":
    sys.exit(main())
