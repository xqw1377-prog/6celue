"""Day replay findings from execution_events + local trades. Research-only."""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from strategy_research.iqta_maps.contracts import research_output_envelope
from strategy_research.iqta_maps.live_reads import iter_events_in_window, load_agents, load_orthogonal
from strategy_research.iqta_maps.profit_ledger.sources import load_local_trades

NOTABLE = {
    "GATE_BLOCKED",
    "INTENT_CREATED",
    "PERMISSION_GRANTED",
    "ORDER_SUBMIT_ATTEMPT",
    "ORDER_SUBMIT_ACK",
    "ORDER_FILLED",
    "CONFIRMED",
    "STOP_PLACED",
    "STOP_EXIT",
    "TP_EXIT",
    "POSITION_RECONCILED",
    "CLOSE_ORDER_UNKNOWN",
}

MAX_TIMELINE = 160
MAX_PER_SYMBOL = 48
MAX_JUDGE_PER_SYMBOL = 16

JUDGE_EVENTS = {"GATE_BLOCKED", "PERMISSION_GRANTED"}
TRADE_EVENTS = {
    "INTENT_CREATED",
    "ORDER_SUBMIT_ATTEMPT",
    "ORDER_SUBMIT_ACK",
    "ORDER_FILLED",
    "STOP_PLACED",
    "STOP_EXIT",
    "TP_EXIT",
    "CONFIRMED",
}
STRATEGY_EVENTS = {"POSITION_RECONCILED", "CLOSE_ORDER_UNKNOWN", "LOT_OPEN"}


def event_lane(ev: str) -> str:
    e = str(ev or "")
    if e in JUDGE_EVENTS:
        return "判断"
    if e in TRADE_EVENTS:
        return "交易"
    if e in STRATEGY_EVENTS:
        return "策略"
    return "其他"


def _append_sym_event(bucket: dict[str, Any], ev: dict[str, Any]) -> None:
    """Keep trade/strategy evidence; cap judge events so GATE_BLOCKED cannot hide fills."""
    tl: list[dict[str, Any]] = bucket["timeline"]
    lane = ev.get("lane")
    if lane == "判断":
        n_j = sum(1 for x in tl if x.get("lane") == "判断")
        if n_j >= MAX_JUDGE_PER_SYMBOL:
            for i, x in enumerate(tl):
                if x.get("lane") == "判断":
                    del tl[i]
                    break
        tl.append(ev)
        return
    while len(tl) >= MAX_PER_SYMBOL:
        dropped = False
        for i, x in enumerate(tl):
            if x.get("lane") == "判断":
                del tl[i]
                dropped = True
                break
        if not dropped:
            tl.pop(0)
    tl.append(ev)


def _trim_event(row: dict[str, Any]) -> dict[str, Any]:
    ev = row.get("event")
    return {
        "ts_ms": row.get("_ts_ms"),
        "event": ev,
        "lane": event_lane(str(ev or "")),
        "symbol": str(row.get("symbol") or "").upper(),
        "side": row.get("side"),
        "stage": row.get("stage"),
        "reason": str(row.get("reason") or "")[:240],
        "client_order_id": row.get("client_order_id") or "",
        "order_id": row.get("order_id") or 0,
        "source": "state_live/execution_events.jsonl",
    }


def build_replay(
    *,
    state_dir: Path,
    start_ms: int,
    end_ms: int,
    research_day: str,
    symbols: list[str],
) -> dict[str, Any]:
    state_dir = Path(state_dir)
    ev_path = state_dir / "execution_events.jsonl"
    if not ev_path.exists():
        payload = research_output_envelope(
            schema="daily_replay_findings_v1",
            research_day=research_day,
            window_ms={"start": start_ms, "end": end_ms},
            generated_at_utc=datetime.now(timezone.utc).isoformat(),
            status="MISSING_SOURCE",
            missing_reason="execution_events.jsonl not found",
            account={"n_events": 0},
            by_symbol={},
            timeline=[],
            findings=[],
        )
        payload["input_hash"] = hashlib.sha256(
            str(sorted(payload.items())).encode("utf-8")
        ).hexdigest()[:16]
        return payload

    counts = Counter()
    side_blocked = Counter()
    side_intent = Counter()
    by_sym: dict[str, dict[str, Any]] = {
        s: {
            "symbol": s,
            "n_gate_blocked": 0,
            "n_intent": 0,
            "n_fill": 0,
            "n_permission": 0,
            "last_gate_reason": None,
            "last_fill_reason": None,
            "timeline": [],
            "gate_reasons": Counter(),
        }
        for s in symbols
    }
    notable: list[dict[str, Any]] = []
    n_all = 0
    for row in iter_events_in_window(state_dir, start_ms, end_ms):
        n_all += 1
        ev = str(row.get("event") or "")
        counts[ev] += 1
        sym = str(row.get("symbol") or "").upper()
        side = str(row.get("side") or "").upper()
        bucket = by_sym.get(sym)
        if ev == "GATE_BLOCKED":
            if side in ("LONG", "BUY"):
                side_blocked["long"] += 1
            elif side in ("SHORT", "SELL"):
                side_blocked["short"] += 1
            if bucket is not None:
                bucket["n_gate_blocked"] += 1
                reason = str(row.get("reason") or ev)[:160]
                bucket["last_gate_reason"] = reason
                bucket["gate_reasons"][reason.split(";")[0][:80]] += 1
        if ev == "INTENT_CREATED":
            if side in ("LONG", "BUY"):
                side_intent["long"] += 1
            elif side in ("SHORT", "SELL"):
                side_intent["short"] += 1
            if bucket is not None:
                bucket["n_intent"] += 1
        if ev == "ORDER_FILLED" and bucket is not None:
            bucket["n_fill"] += 1
            bucket["last_fill_reason"] = str(row.get("reason") or "")[:160]
        if ev == "PERMISSION_GRANTED" and bucket is not None:
            bucket["n_permission"] += 1
        if ev in NOTABLE:
            trimmed = _trim_event(row)
            notable.append(trimmed)
            if bucket is not None:
                _append_sym_event(bucket, trimmed)

    if len(notable) > MAX_TIMELINE:
        notable = notable[-MAX_TIMELINE:]

    agents = load_agents(state_dir)
    ortho = load_orthogonal(state_dir)
    lots = ortho.get("lots") if isinstance(ortho.get("lots"), dict) else {}
    open_by_sym: dict[str, dict[str, Any]] = {}
    for lot in lots.values():
        if not isinstance(lot, dict):
            continue
        raw = str(lot.get("symbol") or "").upper()
        sym = raw if raw.endswith("USDT") else (raw + "USDT" if raw else "")
        if not sym:
            continue
        open_by_sym[sym] = {
            "side": lot.get("entry_direction"),
            "opened_at_ms": lot.get("opened_at"),
            "engine": lot.get("origin_engine"),
            "mode": lot.get("entry_mode_at_open"),
            "source": "orthogonal_state.json lots",
        }

    local_trades = load_local_trades(state_dir)
    trade_hits: dict[str, int] = defaultdict(int)
    for t in local_trades:
        ts = float(t.get("close_fill_ts") or t.get("open_fill_ts") or t.get("ts") or 0.0)
        ts_ms = int(ts * 1000) if ts < 1e12 else int(ts)
        if start_ms and ts_ms < start_ms:
            continue
        if end_ms and ts_ms > end_ms:
            continue
        sym = str(t.get("symbol") or "").upper()
        if sym:
            trade_hits[sym] += 1

    findings: list[dict[str, Any]] = []
    for sym in symbols:
        b = by_sym[sym]
        ag = agents.get(sym) or {}
        pos_open = bool(ag.get("position_open"))
        pos_side = ag.get("position_side")
        pos_pnl = ag.get("position_pnl")
        lot = open_by_sym.get(sym)
        if b["n_intent"] and b["n_fill"] == 0 and not pos_open:
            findings.append(
                {
                    "kind": "INTENT_NO_FILL",
                    "symbol": sym,
                    "title": f"{sym.replace('USDT','')} 有意图但未见成交",
                    "detail": f"intent={b['n_intent']} fill={b['n_fill']} last_gate={b['last_gate_reason'] or '—'}",
                    "source": "execution_events.jsonl",
                }
            )
        if b["n_gate_blocked"] >= 20 and pos_open:
            findings.append(
                {
                    "kind": "BLOCKED_BUT_OPEN",
                    "symbol": sym,
                    "title": f"{sym.replace('USDT','')} 多次拦截后仍有仓",
                    "detail": f"blocked={b['n_gate_blocked']} side={pos_side} upnl={pos_pnl}",
                    "source": "execution_events.jsonl + state.json agents",
                }
            )
        if lot and pos_open:
            findings.append(
                {
                    "kind": "OPEN_LOT",
                    "symbol": sym,
                    "title": f"{sym.replace('USDT','')} 持仓 {lot.get('side')}",
                    "detail": f"mode={lot.get('mode')} engine={lot.get('engine')} opened_at={lot.get('opened_at_ms')}",
                    "source": lot.get("source"),
                }
            )
        b["gate_reasons"] = dict(b["gate_reasons"].most_common(6))
        b["position_open"] = pos_open
        b["position_side"] = pos_side
        b["position_pnl"] = pos_pnl
        b["open_lot"] = lot
        b["local_trades_in_window"] = trade_hits.get(sym, 0)
        b["status"] = "OK"
        if lot:
            lot_ev = {
                "ts_ms": lot.get("opened_at_ms"),
                "event": "LOT_OPEN",
                "lane": "策略",
                "symbol": sym,
                "side": lot.get("side"),
                "stage": "lot",
                "reason": f"engine={lot.get('engine')} mode={lot.get('mode')}",
                "source": lot.get("source"),
            }
            _append_sym_event(b, lot_ev)
            notable.append(lot_ev)
        b["n_judge"] = sum(1 for x in b["timeline"] if x.get("lane") == "判断")
        b["n_trade"] = sum(1 for x in b["timeline"] if x.get("lane") == "交易")
        b["n_strategy"] = sum(1 for x in b["timeline"] if x.get("lane") == "策略")

    payload = research_output_envelope(
        schema="daily_replay_findings_v1",
        research_day=research_day,
        window_ms={"start": start_ms, "end": end_ms},
        generated_at_utc=datetime.now(timezone.utc).isoformat(),
        status="OK",
        missing_reason=None,
        account={
            "n_events": n_all,
            "n_gate_blocked_long": side_blocked.get("long", 0),
            "n_gate_blocked_short": side_blocked.get("short", 0),
            "n_long_intent": side_intent.get("long", 0),
            "n_short_intent": side_intent.get("short", 0),
            "n_order_filled": int(counts.get("ORDER_FILLED", 0)),
            "n_judge": sum(1 for x in notable if x.get("lane") == "判断"),
            "n_trade": sum(1 for x in notable if x.get("lane") == "交易"),
            "n_strategy": sum(1 for x in notable if x.get("lane") == "策略"),
            "event_counts": dict(counts.most_common(20)),
            "source": "state_live/execution_events.jsonl",
        },
        by_symbol={s: by_sym[s] for s in symbols},
        timeline=notable,
        findings=findings[:24],
        grants_entry_permission=False,
    )
    raw = {k: v for k, v in payload.items() if k != "input_hash"}
    # timelines are large; hash without per-event lists
    slim = {k: v for k, v in raw.items() if k not in ("timeline", "by_symbol")}
    payload["input_hash"] = hashlib.sha256(
        __import__("json").dumps(slim, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:16]
    return payload
