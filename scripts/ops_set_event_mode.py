#!/usr/bin/env python3
"""Ops: set dashboard event_state without hand-editing JSON."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from dashboard.state import EventState, read_event_state, write_event_state

CONTRACT_VERSION = "exec_safety_contract_v1"


def _state_dir(arg: str | None) -> Path:
    raw = arg or os.environ.get("V5_STATE_DIR") or "state_live"
    p = Path(raw)
    if not p.is_absolute():
        p = _ROOT / p
    return p.resolve()


def main() -> int:
    ap = argparse.ArgumentParser(description="Set live event_state.mode (e.g. REDUCE_ONLY).")
    ap.add_argument("--mode", required=True, help="NORMAL | REDUCE_ONLY | PANIC_EXIT | …")
    ap.add_argument("--reason", required=True, help="Human-readable reason stored on disk")
    ap.add_argument("--state-dir", default=None)
    ap.add_argument("--requested-by", default="exec_safety_ops")
    ap.add_argument("--read-back", action="store_true", default=True)
    args = ap.parse_args()

    sd = _state_dir(args.state_dir)
    cur = read_event_state(state_dir=sd)
    now = time.time()
    mode = str(args.mode or "").upper().strip()
    next_state = EventState(
        mode=mode,
        execution_mode=cur.execution_mode or "manual",
        auto_ready_streak=int(getattr(cur, "auto_ready_streak", 0) or 0),
        auto_cooldown_until=0.0,
        requested_by=str(args.requested_by or "exec_safety_ops"),
        reason=str(args.reason or "").strip()[:500],
        bias=cur.bias or "WAIT",
        confidence=float(getattr(cur, "confidence", 0.0) or 0.0),
        bias_reason=str(getattr(cur, "bias_reason", "") or ""),
        ready_to_execute=False,
        candidate_symbols=[],
        execute_hint="",
        updated_at=now,
        last_applied_at=float(getattr(cur, "last_applied_at", 0.0) or 0.0),
        status="requested",
        message=CONTRACT_VERSION,
    )
    write_event_state(next_state, state_dir=sd)
    out = {
        "ok": True,
        "state_dir": str(sd),
        "mode": mode,
        "reason": next_state.reason,
        "requested_by": next_state.requested_by,
        "updated_at": next_state.updated_at,
        "contract_version": CONTRACT_VERSION,
        "path": str(sd / "event_state.json"),
    }
    if args.read_back:
        rb = read_event_state(state_dir=sd)
        out["read_back"] = {
            "mode": rb.mode,
            "reason": rb.reason,
            "updated_at": rb.updated_at,
            "status": rb.status,
            "message": rb.message,
        }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
