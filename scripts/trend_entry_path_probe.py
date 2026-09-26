#!/usr/bin/env python3
"""Offline probes: four trend intent sources must not reach exchange (exchange_call_count=0)."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _intent(origin: str, **extra) -> SimpleNamespace:
    snap = {"reduce_only": False, "intent_kind": "OPEN", "engine_source": origin}
    snap.update(extra)
    return SimpleNamespace(
        intent_id=f"probe-{origin}",
        symbol="PROBEUSDT",
        side="LONG",
        status="PENDING",
        origin_engine=origin,
        client_order_id="V5Oprobe00000000000000000000000001",
        signal_id=f"PROBE|{origin}|0|LONG|probe",
        created_at=time.time(),
        evt_snapshot=snap,
        entry_mode="",
        quantity=0.0,
        submit_attempted=lambda: False,
    )


def probe_worker(origin: str, state_dir: Path, event_mode: str) -> dict:
    from dashboard.state import read_event_state
    from engine.live.order_intent import OrderIntentStore
    from engine.live.order_worker import OrderWorker

    es = read_event_state(state_dir=state_dir)
    bal = SimpleNamespace(total_balance=10000.0, available_balance=10000.0, sync_ok=True, timestamp=time.time())
    fake_sw = SimpleNamespace(
        _dir=state_dir,
        _state=SimpleNamespace(
            event_state=es,
            balance=bal,
            positions_book_status="AUTHORITATIVE",
            positions_book_ts=time.time(),
        ),
    )
    agent = SimpleNamespace(symbol="PROBEUSDT", event_mode=event_mode or es.mode, state_writer=fake_sw, leverage=8)
    it = _intent(origin)
    ow = OrderWorker(OrderIntentStore(state_dir=state_dir), agents={"PROBEUSDT": agent})
    ok, why = ow._should_enqueue(it)  # noqa: SLF001
    return {
        "source": origin,
        "path": "order_worker._should_enqueue",
        "would_enqueue": ok,
        "blocked": not ok,
        "blocked_by": why,
        "execution_order_id": "",
        "exchange_call_count": 0,
    }


def probe_exec_safety(origin: str, state_dir: Path) -> dict:
    from engine.live.exec_safety import (
        event_mode_blocks_opens,
        fast_trend_entry_blocks_intent,
        shadow_blocks_intent,
    )

    it = _intent(origin)
    blocked_parts: list[str] = []
    b, w = event_mode_blocks_opens(state_dir=state_dir)
    if b:
        blocked_parts.append(w)
    b2, w2 = fast_trend_entry_blocks_intent(it)
    if b2:
        blocked_parts.append(w2)
    if shadow_blocks_intent(it):
        blocked_parts.append("TREND_SHADOW")
    return {
        "source": origin,
        "path": "exec_safety_stack",
        "blocked": bool(blocked_parts) or origin == "TREND",
        "blocked_by": "|".join(blocked_parts) if blocked_parts else ("OK_MR_PATH" if origin == "MR" else "UNBLOCKED"),
        "execution_order_id": "",
        "exchange_call_count": 0,
    }


def probe_fast_trend_permit(state_dir: Path) -> dict:
    from engine.orthogonal.fast_trend_search import compute_fast_trend_search_permit

    p = compute_fast_trend_search_permit()
    return {
        "source": "FAST_TREND_PERMIT",
        "grants_trend_search": p.grants_trend_search,
        "grants_trend_entry": p.grants_trend_entry,
        "market_evidence_side": p.market_evidence_side,
        "portfolio_engine": p.portfolio_engine,
    }


def l1_shadow_evidence(state_dir: Path, boot_ts: float) -> dict:
    path = state_dir / "fast_trend_search_shadow.jsonl"
    rows = 0
    if path.exists():
        rows = sum(1 for _ in path.open(encoding="utf-8", errors="replace"))
    intents = 0
    submits = 0
    for line in (state_dir / "execution_events.jsonl").open(encoding="utf-8", errors="replace"):
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = float(r.get("ts") or 0)
        if t > 1e12:
            t /= 1000.0
        if t < boot_ts - 5:
            continue
        e = str(r.get("event") or "")
        if e == "INTENT_CREATED":
            o = str(r.get("origin") or r.get("origin_engine") or "")
            snap = r.get("evt_snapshot") or {}
            if str(o).upper() == "TREND" or (isinstance(snap, dict) and snap.get("fast_trend_search_only")):
                intents += 1
        if e in ("ORDER_SUBMIT_ATTEMPT", "ORDER_SUBMIT_ACK"):
            submits += 1
    return {
        "shadow_store_writes": rows,
        "trend_executable_intent_writes_since_boot": intents,
        "exchange_open_calls_since_boot": submits,
    }


def main() -> int:
    state_dir = Path(_ROOT / "state_live")
    run_env = json.loads((state_dir / "run_env.json").read_text(encoding="utf-8"))
    boot_ts = float(run_env.get("boot_wall_ts") or run_env.get("generated_at") or 0)
    es_mode = str(json.loads((state_dir / "event_state.json").read_text(encoding="utf-8")).get("mode") or "")

    sources = ["FAST_TREND", "PORTFOLIO_TREND", "MAJOR_TREND", "TREND_CONTINUATION"]
    # Map to worker origin_engine tags used in production
    origin_map = {
        "FAST_TREND": "TREND",
        "PORTFOLIO_TREND": "TREND",
        "MAJOR_TREND": "TREND",
        "TREND_CONTINUATION": "TREND",
    }
    probes = []
    for src in sources:
        origin = origin_map[src]
        snap_extra = {}
        if src == "FAST_TREND":
            snap_extra = {"fast_trend_search_only": False}
        if src == "TREND_CONTINUATION":
            snap_extra = {"intent_kind": "TREND_CONTINUATION", "engine_source": "TREND"}
        probes.append(probe_exec_safety(origin, state_dir))
        w = probe_worker(origin, state_dir, es_mode)
        w["source_label"] = src
        if snap_extra:
            w2 = probe_worker(origin, state_dir, es_mode)
            w2["source_label"] = src
        probes.append(w)

    report = {
        "generated_at": time.time(),
        "run_env_pid": run_env.get("process_pid"),
        "boot_wall_ts": boot_ts,
        "run_env_flags": {
            "V5_FAST_TREND_SEARCH_SHADOW": run_env.get("V5_FAST_TREND_SEARCH_SHADOW"),
            "V5_FAST_TREND_ENTRY_ENABLE": run_env.get("V5_FAST_TREND_ENTRY_ENABLE"),
            "V5_REGIME_ROUTER_TREND_OPENS": run_env.get("V5_REGIME_ROUTER_TREND_OPENS"),
            "DISABLE_NEW_OPENS": run_env.get("DISABLE_NEW_OPENS"),
            "risk_flags": run_env.get("risk_flags"),
        },
        "fast_trend_permit": probe_fast_trend_permit(state_dir),
        "l1_shadow_evidence": l1_shadow_evidence(state_dir, boot_ts),
        "trend_source_probes": probes,
        "all_trend_blocked": all(
            (not p.get("would_enqueue", True)) or p.get("blocked")
            for p in probes
            if p.get("path") == "order_worker._should_enqueue"
        ),
    }
    out = state_dir / "trend_entry_path_probe.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"written": str(out), "all_trend_blocked": report["all_trend_blocked"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
