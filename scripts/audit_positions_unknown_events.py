#!/usr/bin/env python3
"""Fold POSITIONS_UNKNOWN log lines into episodes; cross-check gates and opens."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

TZ = timezone(timedelta(hours=8))
REASON_PAT = re.compile(r"POSITIONS_UNKNOWN reason=(?P<r>[^\s—]+)")
TS_PAT = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
AUTH_PAT = re.compile(r"\[Positions\] authoritative|mark_positions_authoritative")
AGENT_PAT = re.compile(r"\[(?P<sym>[A-Z0-9]+USDT)\] BLOCKED: POSITIONS_UNKNOWN")
PROTECT_PAT = re.compile(r"PROTECTION_RESTORE_PENDING|PROTECTION_RESTORE")


def _parse_log_ts(line: str) -> float | None:
    if len(line) < 19:
        return None
    m = TS_PAT.match(line[:19])
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=TZ).timestamp()
    except ValueError:
        return None


def episodes_from_logs(log_paths: list[Path]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for lp in sorted(log_paths):
        open_ep: dict[str, Any] | None = None
        for line in lp.open(encoding="utf-8", errors="replace"):
            ts = _parse_log_ts(line)
            if "POSITIONS_UNKNOWN reason=" in line:
                rm = REASON_PAT.search(line)
                reason = rm.group("r") if rm else "unknown"
                if open_ep is not None:
                    open_ep["end_ts"] = open_ep.get("last_ts")
                    out.append(open_ep)
                open_ep = {
                    "file": lp.name,
                    "reason": reason,
                    "start_ts": ts,
                    "last_ts": ts,
                    "agent_blocks": set(),
                }
            elif open_ep is not None:
                if ts:
                    open_ep["last_ts"] = ts
                am = AGENT_PAT.search(line)
                if am:
                    open_ep["agent_blocks"].add(am.group("sym"))
                if AUTH_PAT.search(line):
                    open_ep["end_ts"] = ts or open_ep.get("last_ts")
                    out.append(open_ep)
                    open_ep = None
        if open_ep is not None:
            open_ep["end_ts"] = None
            out.append(open_ep)
    return out


def merge_episodes(eps: list[dict[str, Any]], gap_s: float = 90.0) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for e in eps:
        e = dict(e)
        e["agent_blocks"] = set(e.get("agent_blocks") or set())
        if (
            merged
            and merged[-1]["file"] == e["file"]
            and merged[-1]["reason"] == e["reason"]
            and (e.get("start_ts") or 0) - (merged[-1].get("end_ts") or merged[-1].get("last_ts") or 0) <= gap_s
        ):
            merged[-1]["last_ts"] = e.get("last_ts") or merged[-1].get("last_ts")
            merged[-1]["end_ts"] = e.get("end_ts")
            merged[-1]["agent_blocks"] |= e["agent_blocks"]
        else:
            merged.append(e)
    for m in merged:
        st = m.get("start_ts") or 0
        en = m.get("end_ts") or m.get("last_ts") or st
        m["duration_s"] = round(max(0.0, float(en) - float(st)), 1) if st else None
        m["agent_blocks"] = sorted(m.get("agent_blocks") or [])
    return merged


def execution_summary(events_path: Path, since_ts: float) -> dict[str, Any]:
    gate = Counter()
    gate_side = Counter()
    gate_sym = Counter()
    algo_unknown = 0
    protect_pending = 0
    intents: list[dict[str, Any]] = []
    for line in events_path.open(encoding="utf-8", errors="replace"):
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = float(r.get("ts") or 0)
        if t > 1e12:
            t /= 1000.0
        if t < since_ts:
            continue
        ev = str(r.get("event") or "")
        if ev == "GATE_BLOCKED" and "POSITIONS_UNKNOWN" in str(r.get("reason") or ""):
            gate["total"] += 1
            gate_side[str(r.get("side") or "UNKNOWN").upper()] += 1
            gate_sym[str(r.get("symbol") or "?")] += 1
        elif ev == "ALGO_BOOK_UNKNOWN":
            algo_unknown += 1
        elif ev == "PROTECTION_RESTORE_PENDING":
            protect_pending += 1
        elif ev == "INTENT_CREATED":
            snap = r.get("evt_snapshot") or {}
            if not (isinstance(snap, dict) and snap.get("reduce_only")):
                intents.append(
                    {
                        "ts": t,
                        "symbol": r.get("symbol"),
                        "side": r.get("side"),
                        "reason": str(r.get("reason") or "")[:120],
                    }
                )
    return {
        "gate_blocked_positions_unknown": int(gate["total"]),
        "gate_by_side": dict(gate_side),
        "gate_top_symbols": gate_sym.most_common(15),
        "algo_book_unknown_events": algo_unknown,
        "protection_restore_pending_events": protect_pending,
        "new_risk_intents": intents,
    }


def read_live_risk_snapshot(state_dir: Path) -> dict[str, Any]:
    snap: dict[str, Any] = {"positions_book_status": None, "event_mode": None}
    st_path = state_dir / "state.json"
    if st_path.exists():
        st = json.loads(st_path.read_text(encoding="utf-8"))
        snap["positions_book_status"] = st.get("positions_book_status")
        snap["positions_book_ts"] = st.get("positions_book_ts")
        es = st.get("event_state") or {}
        snap["event_mode"] = es.get("mode")
        opens = [
            (a.get("symbol"), a.get("position_side"), a.get("position_qty"))
            for a in (st.get("agents") or {}).values()
            if a.get("position_open")
        ]
        snap["open_positions"] = opens
    re_path = state_dir / "run_env.json"
    if re_path.exists():
        re = json.loads(re_path.read_text(encoding="utf-8"))
        rf = re.get("risk_flags") or {}
        snap["disable_new_opens"] = bool(rf.get("disable_new_opens")) or str(re.get("DISABLE_NEW_OPENS", "")).strip() in {
            "1",
            "true",
        }
        snap["run_env_generated_at"] = re.get("generated_at")
        snap["param_hash"] = re.get("param_hash")
        snap["strategy_version"] = re.get("V5_STRATEGY_VERSION")
        snap["restricted_boot"] = re.get("RESTRICTED_BOOT")
    pid_path = state_dir / "pids" / "live.pid"
    if pid_path.exists():
        try:
            snap["live_pid_hint"] = int((pid_path.read_text(encoding="utf-8") or "0").strip() or 0)
        except ValueError:
            snap["live_pid_hint"] = 0
    return snap


def git_head(repo: Path) -> str:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
            text=True,
            timeout=5,
        )
        return out.strip()
    except Exception:
        return ""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state-dir", type=Path, default=Path("state_live"))
    ap.add_argument("--since", default="2026-09-18", help="UTC+8 calendar day YYYY-MM-DD")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    state_dir = args.state_dir.resolve()
    day = datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=TZ)
    since_ts = day.timestamp()
    logs_dir = state_dir / "logs"
    log_paths = [p for p in logs_dir.glob("live_*.out.log") if p.stat().st_mtime >= since_ts - 86400]

    raw_eps = episodes_from_logs(log_paths)
    merged = merge_episodes(raw_eps)
    day_eps = [e for e in merged if (e.get("start_ts") or 0) >= since_ts]

    all_syms: set[str] = set()
    for e in day_eps:
        all_syms.update(e.get("agent_blocks") or [])

    reasons = Counter(str(e.get("reason") or "?") for e in day_eps)
    durs = [e["duration_s"] for e in day_eps if e.get("duration_s") is not None]
    durs_sorted = sorted(durs)

    exec_sum = execution_summary(state_dir / "execution_events.jsonl", since_ts)
    live = read_live_risk_snapshot(state_dir)

    protect_log_hits = 0
    for lp in log_paths:
        if (lp.stat().st_mtime) < since_ts:
            continue
        for line in lp.open(encoding="utf-8", errors="replace"):
            if PROTECT_PAT.search(line):
                protect_log_hits += 1

    report: dict[str, Any] = {
        "generated_at": time.time(),
        "audit_day_utc8": args.since,
        "git_head": git_head(state_dir.parent),
        "log_files_scanned": len(log_paths),
        "log_line_episodes_raw": len(raw_eps),
        "episodes_merged": len(merged),
        "episodes_on_audit_day": len(day_eps),
        "unknown_reason_counts": dict(reasons),
        "primary_cause_classification": (
            "positions_fetch_timeout_or_fail"
            if reasons.get("positions_fetch_timeout_or_fail", 0) == len(day_eps) and day_eps
            else "mixed"
        ),
        "unique_symbols_agent_blocked": sorted(all_syms),
        "unique_symbol_count": len(all_syms),
        "duration_s_on_day": {
            "total": round(sum(durs), 1),
            "median": durs_sorted[len(durs_sorted) // 2] if durs_sorted else 0,
            "max": max(durs) if durs else 0,
            "episode_count_with_duration": len(durs),
        },
        "execution_events": exec_sum,
        "protection_restore_pending_log_lines": protect_log_hits,
        "live_snapshot_now": live,
        "interpretation": {
            "fail_closed_at_agent_gate": exec_sum["gate_blocked_positions_unknown"] > 0,
            "global_disable_new_opens": bool(live.get("disable_new_opens")),
            "event_reduce_only": str(live.get("event_mode") or "").upper() == "REDUCE_ONLY",
            "new_risk_not_globally_denied_unless_p0": not bool(live.get("disable_new_opens"))
            and str(live.get("event_mode") or "NORMAL").upper() == "NORMAL",
        },
    }

    out = args.out or (state_dir / f"audit_positions_unknown_{args.since.replace('-', '')}.json")
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"written": str(out), "summary": {
        "episodes": len(day_eps),
        "gate_blocks": exec_sum["gate_blocked_positions_unknown"],
        "disable_new_opens": live.get("disable_new_opens"),
        "book": live.get("positions_book_status"),
    }}, ensure_ascii=False))


if __name__ == "__main__":
    main()
