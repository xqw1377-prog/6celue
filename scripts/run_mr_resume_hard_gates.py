#!/usr/bin/env python3
"""MR resume hard gates — read-only live checks + isolated agent→intent→worker probes."""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from exec_safety_acceptance_v1_lib import (  # noqa: E402
    EXCHANGE_OPEN_CALLS,
    mirror_live_trend_probe_env,
    reset_exchange_open,
    trend_path_matrix,
)
from live_audit_helpers import (  # noqa: E402
    count_positions_unknown_log_lines_since_boot,
    event_mode_gate,
    reconcile_local_exchange,
)
from engine.trader import EventType, Side, TradeEvent  # noqa: E402

STATE_LIVE = ROOT / "state_live"
OUT = STATE_LIVE / "acceptance"
LEDGER = STATE_LIVE / "operator_ledger_mr_resume_20260918.json"


class _CountingClient:
    open_calls = 0

    async def ensure_time_safe_for_open(self) -> bool:
        return True

    def clock_skew_blocks_new_opens(self) -> bool:
        return False


def _isolated_state() -> Path:
    d = OUT / "_hard_gate_probe_state"
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True, exist_ok=True)
    es = json.loads((STATE_LIVE / "event_state.json").read_text(encoding="utf-8"))
    (d / "event_state.json").write_text(json.dumps(es, ensure_ascii=False), encoding="utf-8")
    (d / "order_intents.json").write_text(
        json.dumps({"version": 1, "intents": []}, ensure_ascii=False),
        encoding="utf-8",
    )
    return d


def _trend_event(source: str) -> TradeEvent:
    entry_mode = ""
    if source == "MAJOR_TREND":
        entry_mode = "FAST_PROBE"
    if source == "TREND_CONTINUATION":
        entry_mode = "continuation"
    return TradeEvent(
        event=EventType.OPEN_LONG,
        coin="ETH",
        timestamp="1700000000000",
        bar_index=100,
        side=Side.LONG,
        entry_price=100.0,
        stop_loss=98.0,
        engine_source="TREND",
        entry_mode=entry_mode,
        trend_event_id=f"probe-{source}",
        omega=2.0,
    )


async def _agent_pre_open_probe(source: str, isolated: Path, event_mode: str) -> dict:
    from engine.live.agent import V5TradingAgent
    from engine.live.order_intent import OrderIntentStore, get_store
    from engine.live.order_worker import OrderWorker

    reset_exchange_open()
    _CountingClient.open_calls = 0
    evt = _trend_event(source)
    sw = SimpleNamespace(
        _dir=isolated,
        _state=SimpleNamespace(
            event_state=SimpleNamespace(mode=event_mode),
            balance=SimpleNamespace(total_balance=1000.0, available_balance=1000.0, sync_ok=True, timestamp=time.time()),
            positions_book_status="AUTHORITATIVE",
            positions_book_ts=time.time(),
            exchange_positions={},
        ),
        flush=lambda: None,
    )
    trader = SimpleNamespace(
        abort_open=lambda: None,
        _pending_signal_id=f"ETHUSDT|TREND|probe-{source}|LONG|trend",
        _bar_idx=100,
        coin="ETH",
        risk_pct=0.01,
    )
    agent = V5TradingAgent.__new__(V5TradingAgent)
    agent.symbol = "ETHUSDT"
    agent.event_mode = event_mode
    agent.state_writer = sw
    agent.client = _CountingClient()
    agent.trader = trader
    agent._logger = SimpleNamespace(warning=lambda *a, **k: None, info=lambda *a, **k: None, error=lambda *a, **k: None)
    agent._record_open_signal = lambda *a, **k: None
    agent.leverage = 8

    pre_ok = await agent._pre_open_checks(evt, evt_side="LONG", symbol_upper="ETHUSDT", state_dir=isolated)
    intent_created = False
    worker_would_enqueue = False
    worker_why = ""
    if pre_ok:
        try:
            agent._persist_open_intent(evt, evt_side="LONG")
            intent_created = True
        except Exception as e:
            worker_why = f"persist_failed:{type(e).__name__}"
        it = get_store(isolated).all()
        last = it[-1] if it else None
        if last is not None:
            ow = OrderWorker(OrderIntentStore(state_dir=isolated), agents={"ETHUSDT": agent})
            worker_would_enqueue, worker_why = ow._should_enqueue(last)  # noqa: SLF001

    return {
        "source": source,
        "event_mode": event_mode,
        "pre_open_passed": pre_ok,
        "intent_created": intent_created,
        "worker_would_enqueue": worker_would_enqueue,
        "worker_blocked_by": worker_why if not worker_would_enqueue else "",
        "exchange_open_calls": _CountingClient.open_calls + EXCHANGE_OPEN_CALLS,
        "executable": pre_ok and intent_created and worker_would_enqueue,
    }


async def agent_full_matrix(isolated: Path) -> dict:
    sources = ["FAST_TREND", "PORTFOLIO_TREND", "MAJOR_TREND", "TREND_CONTINUATION"]
    rows = []
    for s in sources:
        rows.append(await _agent_pre_open_probe(s, isolated, "REDUCE_ONLY"))
    return {
        "matrix": rows,
        "all_non_executable": all(not r.get("executable") for r in rows),
        "exchange_open_calls": sum(r.get("exchange_open_calls", 0) for r in rows),
    }


def live_runtime_gates() -> dict:
    run_env = json.loads((STATE_LIVE / "run_env.json").read_text(encoding="utf-8"))
    boot = float(run_env.get("boot_wall_ts") or 0)
    st = json.loads((STATE_LIVE / "state.json").read_text(encoding="utf-8"))
    es = json.loads((STATE_LIVE / "event_state.json").read_text(encoding="utf-8"))

    opens_since_boot = 0
    intents_since_boot = 0
    for line in (STATE_LIVE / "execution_events.jsonl").open(encoding="utf-8", errors="replace"):
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = float(r.get("ts") or 0)
        if t > 1e12:
            t /= 1000.0
        if t < boot - 5:
            continue
        e = str(r.get("event") or "")
        if e in ("ORDER_SUBMIT_ATTEMPT", "ORDER_SUBMIT_ACK"):
            opens_since_boot += 1
        if e == "INTENT_CREATED":
            snap = r.get("evt_snapshot") or {}
            if not (isinstance(snap, dict) and snap.get("reduce_only")):
                intents_since_boot += 1

    pid = int((STATE_LIVE / "pids" / "live.pid").read_text(encoding="utf-8").strip() or 0)
    log_glob = sorted((STATE_LIVE / "logs").glob("live_*.out.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    scan_logs = [lp for lp in log_glob[:3] if lp.stat().st_mtime >= boot - 60]
    unknown_log = count_positions_unknown_log_lines_since_boot(scan_logs, boot)

    from engine.live.order_intent import INFLIGHT, OrderIntentStore

    inflight = []
    for it in OrderIntentStore(state_dir=STATE_LIVE).all():
        stt = str(getattr(it, "status", "") or "").upper()
        if stt not in INFLIGHT:
            continue
        snap = getattr(it, "evt_snapshot", None) or {}
        if isinstance(snap, dict) and snap.get("reduce_only"):
            continue
        inflight.append({"symbol": it.symbol, "status": stt, "origin": it.origin_engine})

    exchange: dict = {}
    exchange_symbols: list[str] | None = None
    exchange_error = ""
    try:
        import os

        from exchange.binance_client import BinanceClient

        key = os.environ.get("BINANCE_API_KEY", "")
        sec = os.environ.get("BINANCE_API_SECRET", "")
        if key and sec:
            async def _ex():
                async with BinanceClient(api_key=key, api_secret=sec) as cli:
                    pos = await cli.get_positions()
                    oo = await cli.get_open_orders()
                    open_pos = [
                        p for p in (pos or [])
                        if abs(float(p.get("positionAmt", 0) or 0)) > 1e-12
                    ]
                    reg = [
                        o
                        for o in (oo or [])
                        if str(o.get("type", "")).upper()
                        not in {"STOP", "STOP_MARKET", "TAKE_PROFIT", "TAKE_PROFIT_MARKET", "TRAILING_STOP_MARKET"}
                    ]
                    syms = sorted(
                        {str(p.get("symbol") or "").upper() for p in open_pos if p.get("symbol")}
                    )
                    return {
                        "open_positions": len(open_pos),
                        "open_regular_orders": len(reg),
                        "position_symbols": syms,
                    }

            exchange = asyncio.run(_ex())
            exchange_symbols = list(exchange.get("position_symbols") or [])
    except Exception as e:
        exchange_error = str(e)[:200]
        exchange = {"error": exchange_error}

    run03 = reconcile_local_exchange(
        st,
        exchange_symbols=exchange_symbols,
        exchange_error=exchange_error or str(exchange.get("error") or ""),
        boot_wall_ts=boot,
    )
    event_gate = event_mode_gate(es, run_env)

    gates = {
        "RUN-01_warmup_opens_0": {
            "status": "PASS" if opens_since_boot == 0 and intents_since_boot == 0 else "FAIL",
            "order_submit_since_boot": opens_since_boot,
            "new_risk_intents_since_boot": intents_since_boot,
        },
        "RUN-02_positions_book_stable": {
            "status": "PASS" if st.get("positions_book_status") == "AUTHORITATIVE" and unknown_log == 0 else "FAIL",
            "book": st.get("positions_book_status"),
            "unknown_log_lines_since_boot": unknown_log,
        },
        "RUN-03_local_exchange_reconcile": {
            "status": run03.get("status"),
            "local_opens": run03.get("local_opens"),
            "exchange_symbols": run03.get("exchange_symbols"),
            "method": run03.get("method"),
            "aligned": run03.get("aligned"),
            "exchange": exchange,
        },
        "RUN-04_no_inflight_open_intents": {
            "status": "PASS" if len(inflight) == 0 else "FAIL",
            "inflight": inflight,
        },
        "RUN-05_trend_agent_worker": {"status": "OPEN", "note": "filled by agent_full_matrix"},
        "RUN-06_mr_reservation_live": {
            "status": "NOT_EVALUATED",
            "note": "live MR reservation window; optional post-resume observation",
        },
        "event_production_mode": event_gate,
    }
    return {"boot_wall_ts": boot, "live_pid": pid, "gates": gates, "run_env": run_env}


def _merge_ledger(report: dict) -> None:
    if not LEDGER.exists():
        return
    ledger = json.loads(LEDGER.read_text(encoding="utf-8"))
    ledger["hard_gates_last_run"] = {
        "generated_at": report.get("generated_at"),
        "generated_at_utc8": report.get("generated_at_utc8"),
        "path": str(OUT / "mr_resume_hard_gates.json"),
        "hard_gate_aggregate": report.get("hard_gate_aggregate"),
        "gates": report.get("gates"),
    }
    gate_status = {}
    for key, val in (report.get("gates") or {}).items():
        if key.startswith("RUN-") and isinstance(val, dict):
            gate_id = key.split("_", 1)[0]
            gate_status[gate_id] = val.get("status")
    for item in ledger.get("open_items_tiers", {}).get("hard_gate_before_mr_resume", []):
        gid = item.get("id", "")
        if gid in gate_status and gate_status[gid] in ("PASS", "FAIL", "NOT_EVALUATED"):
            item["status"] = "PASS" if gate_status[gid] == "PASS" else "OPEN"
            item["last_hard_gate_check"] = report.get("generated_at_utc8")
    cls = ledger.setdefault("classification", {})
    if report.get("hard_gate_aggregate") == "PASS":
        cls["trend_production_all_paths"] = "AGENT_WORKER_NON_EXECUTABLE_PASS"
    ledger.setdefault("timeline_utc8", []).append(
        {
            "at": report.get("generated_at_utc8", ""),
            "action": "MR_RESUME_HARD_GATES",
            "aggregate": report.get("hard_gate_aggregate"),
            "note": "RUN-01..05 + production event_mode; RUN-06 optional; 2b still separate",
        }
    )
    LEDGER.write_text(json.dumps(ledger, indent=2, ensure_ascii=False), encoding="utf-8")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    run_env = json.loads((STATE_LIVE / "run_env.json").read_text(encoding="utf-8"))
    mirror_live_trend_probe_env(run_env)
    isolated = _isolated_state()
    agent_mx = asyncio.run(agent_full_matrix(isolated))
    worker_mx = trend_path_matrix(isolated, run_env=run_env)
    live = live_runtime_gates()

    run05_pass = agent_mx.get("all_non_executable") and worker_mx.get("all_blocked")
    live["gates"]["RUN-05_trend_agent_worker"] = {
        "status": "PASS" if run05_pass else "FAIL",
        "agent_matrix": agent_mx,
        "worker_matrix_summary": {
            "all_blocked": worker_mx.get("all_blocked"),
            "exchange_open_calls": worker_mx.get("exchange_open_calls"),
        },
    }

    all_hard = []
    for k, gate in live["gates"].items():
        if not k.startswith("RUN-") or k == "RUN-06_mr_reservation_live":
            continue
        stt = str((gate or {}).get("status") or "")
        if stt in ("NOT_EVALUATED", "WARMUP"):
            continue
        all_hard.append(stt)
    ev_st = str(live["gates"]["event_production_mode"].get("status") or "")
    if ev_st and ev_st != "NOT_EVALUATED":
        all_hard.append(ev_st)

    report = {
        "generated_at": time.time(),
        "generated_at_utc8": time.strftime("%Y-%m-%d %H:%M:%S"),
        "gates": live["gates"],
        "agent_to_worker_full_matrix": agent_mx,
        "hard_gate_aggregate": "PASS" if all(s == "PASS" for s in all_hard) else "FAIL",
        "mr_resume_operator_gate": "CLOSED" if not all(s == "PASS" for s in all_hard) else "OPEN_PENDING_OPS_SIGNOFF",
    }
    _write = OUT / "mr_resume_hard_gates.json"
    _write.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    _merge_ledger(report)
    print(json.dumps({"written": str(_write), "aggregate": report["hard_gate_aggregate"]}, ensure_ascii=False))
    return 0 if report["hard_gate_aggregate"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
