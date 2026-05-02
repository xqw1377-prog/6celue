from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _run(cmd: list[str], *, injected_env: dict[str, str] | None = None) -> None:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if injected_env:
        for k, v in injected_env.items():
            env[str(k)] = str(v)
    p = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True)
    if p.returncode != 0:
        raise SystemExit(
            f"command failed ({p.returncode}): {' '.join(cmd)}\nstdout:\n{p.stdout}\nstderr:\n{p.stderr}"
        )


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _coins_from_snapshot_dir(snapshot_dir: str) -> list[str]:
    p = Path(str(snapshot_dir or "").strip())
    bars = p / "bars"
    if not bars.exists():
        bars = p
        if not bars.exists():
            return []
    coins: list[str] = []
    for f in sorted(bars.glob("*.jsonl")):
        sym = str(f.stem or "").upper().strip()
        if not sym:
            continue
        if sym.endswith("USDT"):
            sym = sym[: -len("USDT")]
        if sym and sym not in coins:
            coins.append(sym)
    return coins


def main() -> None:
    ap = argparse.ArgumentParser(description="Run live-vs-offline consistency acceptance for a fixed UTC window.")
    ap.add_argument("--window-start-utc", required=True)
    ap.add_argument("--window-end-utc", required=True)
    ap.add_argument("--out-prefix", default="")
    ap.add_argument("--max-delta-sec", type=float, default=720.0)
    ap.add_argument("--snapshot-dir", type=str, default="", help="Replay snapshot dir (outputs/live_feed_snapshots/...); if empty, capture a new snapshot for this window")
    ap.add_argument("--run-env", type=str, default="", help="Run env json (defaults to latest state_live/run_env_archive/run_env_*.json if exists)")
    args = ap.parse_args()

    ws = str(args.window_start_utc).strip()
    we = str(args.window_end_utc).strip()
    if not ws or not we:
        raise SystemExit("window-start-utc and window-end-utc are required")

    stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    prefix = str(args.out_prefix).strip() or f"consistency_accept_{stamp}"
    out1 = ROOT / "docs" / "baselines" / f"{prefix}_compare.json"
    out2 = ROOT / "docs" / "baselines" / f"{prefix}_precision.json"
    out3 = ROOT / "docs" / "baselines" / f"{prefix}_input_hash.json"

    injected_env: dict[str, str] = {}
    run_env_raw = str(getattr(args, "run_env", "") or "").strip()
    run_env_path: Path | None = None
    if run_env_raw:
        p = Path(run_env_raw)
        if not p.is_absolute():
            p = ROOT / p
        if p.exists():
            run_env_path = p
    else:
        arc_dir = ROOT / "state_live" / "run_env_archive"
        if arc_dir.exists():
            cands = sorted(arc_dir.glob("run_env_*.json"), key=lambda x: x.stat().st_mtime, reverse=True)
            if cands:
                run_env_path = cands[0]
    if run_env_path is not None and run_env_path.exists():
        try:
            obj = _load_json(run_env_path)
            for k, v in obj.items():
                ks = str(k)
                if not ks.isupper():
                    continue
                injected_env[ks] = str(v)
        except Exception:
            injected_env = {}

    snapshot_dir = str(args.snapshot_dir or "").strip()
    if not snapshot_dir:
        snapshot_dir = str(ROOT / "outputs" / "live_feed_snapshots" / f"{prefix}_snapshot")
        _run(
            [
                sys.executable,
                "scripts/capture_live_feed_snapshot.py",
                "--window-start-utc",
                ws,
                "--window-end-utc",
                we,
                "--out-dir",
                snapshot_dir,
            ]
        )

    _run(
        [
            sys.executable,
            "scripts/check_input_hash_match.py",
            "--window-start-utc",
            ws,
            "--window-end-utc",
            we,
            "--replay-feed",
            snapshot_dir,
            "--out",
            str(out3),
        ]
        , injected_env=injected_env
    )

    _run(
        [
            sys.executable,
            "scripts/compare_live_vs_offline_last24h.py",
            "--window-start-utc",
            ws,
            "--window-end-utc",
            we,
            "--replay-feed",
            snapshot_dir,
            "--emit-trades",
            "--strict-comparable-only",
            "--offline-mode",
            "strategy_chain",
            "--out",
            str(out1),
        ]
        , injected_env=injected_env
    )
    _run(
        [
            sys.executable,
            "scripts/precision_diff_last24h.py",
            "--coins",
            ",".join(_coins_from_snapshot_dir(snapshot_dir)),
            "--window-start-utc",
            ws,
            "--window-end-utc",
            we,
            "--offline-mode",
            "strategy_chain",
            "--replay-feed",
            snapshot_dir,
            "--max-delta-sec",
            str(float(args.max_delta_sec)),
            "--out",
            str(out2),
        ]
        , injected_env=injected_env
    )

    h = _load_json(out3)
    c = _load_json(out1)
    p = _load_json(out2)

    rows = p.get("per_coin") or []
    off_total = sum(int(r.get("offline_trades") or 0) for r in rows)
    live_total = sum(int(r.get("live_exchange_truth_trades") or r.get("live_trades") or 0) for r in rows)
    matched_total = sum(int(r.get("matched") or 0) for r in rows)
    mismatch_total = sum(int(r.get("mismatch_outcome") or 0) for r in rows)
    non_ex_total = sum(
        int(
            r.get("live_non_exchange_trades_in_window")
            or r.get("live_non_exchange_trades")
            or r.get("live_other_trades")
            or 0
        )
        for r in rows
    )
    cmp_rows = c.get("rows") or []
    strict_linked_matched = 0
    strict_unmatched_exchange = 0
    exchange_missing_strict_link = 0
    strict_unmatched_offline = 0
    for r in cmp_rows:
        ms = r.get("match_stats") or {}
        strict_linked_matched += int(ms.get("strict_linked_matched") or 0)
        strict_unmatched_exchange += int(ms.get("strict_unmatched_exchange") or 0)
        strict_unmatched_offline += int(ms.get("strict_unmatched_offline") or 0)
        exchange_missing_strict_link += int(ms.get("exchange_trades_missing_strict_link") or 0)

    input_hash_match_rate = float(h.get("input_hash_match_rate_pct") or 0.0)
    strict_exchange_total = int(strict_linked_matched) + int(strict_unmatched_exchange)

    passed = (
        input_hash_match_rate >= 100.0
        and exchange_missing_strict_link == 0
        and strict_unmatched_exchange == 0
        and strict_unmatched_offline == 0
        and off_total == strict_exchange_total
        and matched_total == strict_exchange_total
        and mismatch_total == 0
        and non_ex_total == 0
    )
    summary = {
        "snapshot_dir": snapshot_dir,
        "window_start_utc": c.get("window_start_utc"),
        "window_end_utc": c.get("window_end_utc"),
        "input_hash_path": str(out3),
        "input_hash_match_rate_pct": input_hash_match_rate,
        "strict_linked_matched_total": int(strict_linked_matched),
        "strict_unmatched_exchange_total": int(strict_unmatched_exchange),
        "strict_unmatched_offline_total": int(strict_unmatched_offline),
        "exchange_trades_missing_strict_link_total": int(exchange_missing_strict_link),
        "compare_path": str(out1),
        "precision_path": str(out2),
        "offline_trades_total": off_total,
        "live_exchange_trades_total": live_total,
        "strict_exchange_trades_total": strict_exchange_total,
        "matched_total": matched_total,
        "mismatch_outcome_total": mismatch_total,
        "live_non_exchange_trades_total": non_ex_total,
        "acceptance_passed": bool(passed),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
