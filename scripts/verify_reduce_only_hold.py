#!/usr/bin/env python3
"""Post REDUCE_ONLY acceptance: gates, intents, optional exchange book."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _state_dir(arg: str | None) -> Path:
    raw = arg or os.environ.get("V5_STATE_DIR") or "state_live"
    p = Path(raw)
    if not p.is_absolute():
        p = _ROOT / p
    return p.resolve()


def _load_dotenv() -> None:
    env_path = _ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k and k not in os.environ:
            os.environ[k] = v.strip().strip('"').strip("'")


def _synthetic_open_intent(origin: str) -> SimpleNamespace:
    return SimpleNamespace(
        intent_id="probe-open-intent",
        symbol="PROBEUSDT",
        side="LONG",
        status="PENDING",
        origin_engine=origin,
        client_order_id="V5Oprobe00000000000000000000000001",
        signal_id="PROBE|MR|0|LONG|probe",
        created_at=time.time(),
        evt_snapshot={"intent_kind": "OPEN", "reduce_only": False},
        submit_attempted=lambda: False,
    )


def gate_probe(state_dir: Path) -> dict:
    from dashboard.state import read_event_state
    from engine.live.exec_safety import event_mode_blocks_opens, intent_is_reduce_only
    from engine.live.order_intent import OrderIntentStore

    es = read_event_state(state_dir=state_dir)
    results: dict = {
        "event_state": {
            "mode": es.mode,
            "reason": es.reason,
            "updated_at": es.updated_at,
            "message": es.message,
        },
        "probes": [],
    }
    exchange_calls = 0

    class _CountClient:
        async def get_position(self, *_a, **_k):
            nonlocal exchange_calls
            exchange_calls += 1
            return {}

    for origin in ("MR", "TREND"):
        it = _synthetic_open_intent(origin)
        blocked, why = event_mode_blocks_opens(state_dir=state_dir, event_mode=es.mode)
        results["probes"].append(
            {
                "path": "exec_safety.event_mode_blocks_opens",
                "origin": origin,
                "blocked": blocked,
                "blocked_by": why,
            }
        )
        # Worker enqueue path (bind agent + state_writer like live)
        from engine.live.order_worker import OrderWorker

        bal = SimpleNamespace(total_balance=10000.0, available_balance=10000.0, sync_ok=True, timestamp=time.time())
        fake_sw = SimpleNamespace(
            _dir=state_dir,
            _state=SimpleNamespace(event_state=es, balance=bal, positions_book_status="AUTHORITATIVE", positions_book_ts=time.time()),
        )
        agent = SimpleNamespace(
            symbol="PROBEUSDT",
            event_mode=es.mode,
            state_writer=fake_sw,
            leverage=8,
        )
        ow = OrderWorker(OrderIntentStore(state_dir=state_dir), agents={"PROBEUSDT": agent})
        ok, why_w = ow._should_enqueue(it)  # noqa: SLF001
        blocked_w = not ok
        results["probes"].append(
            {
                "path": "order_worker._should_enqueue",
                "origin": origin,
                "blocked": blocked_w,
                "blocked_by": why_w,
            }
        )

    ro = SimpleNamespace(
        symbol="PROBEUSDT",
        side="LONG",
        status="PENDING",
        origin_engine="MR",
        evt_snapshot={"reduce_only": True, "intent_kind": "DELEVERAGE"},
        submit_attempted=lambda: False,
    )
    results["reduce_only_allowed"] = intent_is_reduce_only(ro)

    class _AgentProbe:
        symbol = "PROBEUSDT"
        event_mode = es.mode

        def _event_mode_blocks_open(self):
            from engine.live.exec_safety import event_mode_blocks_opens

            return event_mode_blocks_opens(state_dir=state_dir, event_mode=self.event_mode)

    ag = _AgentProbe()
    blocked_a, why_a = ag._event_mode_blocks_open()
    results["probes"].append(
        {"path": "agent._event_mode_blocks_open", "origin": "MR", "blocked": blocked_a, "blocked_by": why_a}
    )
    results["exchange_call_count"] = exchange_calls
    return results


def scan_intents(state_dir: Path) -> dict:
    from engine.live.order_intent import INFLIGHT, OrderIntentStore

    store = OrderIntentStore(state_dir=state_dir)
    inflight_open: list[dict] = []
    for it in store.all():
        st = str(getattr(it, "status", "") or "").upper()
        if st not in INFLIGHT:
            continue
        snap = getattr(it, "evt_snapshot", None) or {}
        if isinstance(snap, dict) and snap.get("reduce_only"):
            continue
        kind = str(snap.get("intent_kind") or getattr(it, "entry_mode", "") or "")
        if kind.startswith(("DELEVERAGE", "E4_", "E1_", "E3_", "OPPOSITE_CLOSE", "TREND_EXIT")):
            continue
        inflight_open.append(
            {
                "intent_id": getattr(it, "intent_id", ""),
                "symbol": getattr(it, "symbol", ""),
                "status": st,
                "side": getattr(it, "side", ""),
            }
        )
    return {"inflight_open_intents": inflight_open, "count": len(inflight_open)}


def tail_event_log(state_dir: Path, since_ts: float) -> list[str]:
    logs = sorted((state_dir / "logs").glob("live_*.out.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    hits: list[str] = []
    for lp in logs[:2]:
        for line in lp.open(encoding="utf-8", errors="replace"):
            if "[Event] mode=REDUCE_ONLY" in line or "EventMode:REDUCE_ONLY" in line:
                if "REDUCE_ONLY" in line:
                    hits.append(line.strip()[:240])
    return hits[-5:]


async def exchange_snapshot() -> dict:
    from exchange.binance_client import BinanceClient

    key = os.environ.get("BINANCE_API_KEY", "")
    sec = os.environ.get("BINANCE_API_SECRET", "")
    if not key or not sec:
        return {"skipped": True, "error": "missing_api_keys"}
    demo = str(os.environ.get("V5_DEMO", "") or "").strip().lower() in {"1", "true", "yes"}
    testnet = str(os.environ.get("V5_TESTNET", "") or "").strip().lower() in {"1", "true", "yes"}
    async with BinanceClient(api_key=key, api_secret=sec, testnet=testnet, demo=demo) as client:
        positions = await client.get_positions()
        open_pos = []
        for p in positions or []:
            try:
                amt = float(p.get("positionAmt", 0) or 0)
            except (TypeError, ValueError):
                amt = 0.0
            if abs(amt) > 1e-12:
                open_pos.append({"symbol": p.get("symbol"), "amt": amt})
        orders = await client.get_open_orders()
        regular = [
            o
            for o in (orders or [])
            if str(o.get("type", "")).upper()
            not in {"STOP", "STOP_MARKET", "TAKE_PROFIT", "TAKE_PROFIT_MARKET", "TRAILING_STOP_MARKET"}
        ]
        cond = [o for o in (orders or []) if o not in regular]
        return {
            "open_positions": open_pos,
            "open_regular_orders": len(regular),
            "open_conditional_orders": len(cond),
            "regular_symbols": sorted({str(o.get("symbol")) for o in regular})[:20],
        }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state-dir", default=None)
    ap.add_argument("--exchange", action="store_true")
    ap.add_argument("--wait-log-s", type=float, default=12.0)
    args = ap.parse_args()
    sd = _state_dir(args.state_dir)
    t0 = time.time()
    report: dict = {"generated_at": t0, "state_dir": str(sd)}
    report["gates"] = gate_probe(sd)
    report["intents"] = scan_intents(sd)
    if args.wait_log_s > 0:
        time.sleep(float(args.wait_log_s))
    report["log_hits"] = tail_event_log(sd, t0 - 60)
    if args.exchange:
        _load_dotenv()
        report["exchange"] = asyncio.run(exchange_snapshot())
    open_probes = [
        p
        for p in report["gates"]["probes"]
        if p.get("path") in {
            "exec_safety.event_mode_blocks_opens",
            "order_worker._should_enqueue",
            "agent._event_mode_blocks_open",
        }
    ]
    ok = (
        str(report["gates"]["event_state"].get("mode") or "").upper() == "REDUCE_ONLY"
        and all(p.get("blocked") for p in open_probes)
        and report["intents"]["count"] == 0
    )
    report["acceptance_ok"] = ok
    out = sd / "verify_reduce_only_hold.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"written": str(out), "acceptance_ok": ok}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
