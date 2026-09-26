"""Trend capture funnel timestamps. Append-only; never blocks trading."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

FUNNEL = (
    "btc_cross_2pct_ms",
    "detection_ms",
    "decision_ms",
    "mr_frozen_ms",
    "opposite_close_intent_ms",
    "barrier_passed_ms",
    "trend_plan_ms",
    "trend_intent_ms",
    "order_ack_ms",
    "protection_ack_ms",
)


def empty_funnel(event_id: str) -> dict[str, Any]:
    row = {k: 0 for k in FUNNEL}
    row["trend_event_id"] = event_id
    row["mark_ts"] = time.time()
    return row


def mark(row: dict[str, Any], field: str, *, now_ms: int = 0) -> dict[str, Any]:
    out = dict(row or {})
    key = str(field or "")
    if key and not int(out.get(key) or 0):
        out[key] = int(now_ms or int(time.time() * 1000))
    out["mark_ts"] = time.time()
    return out


def latencies_ms(row: dict[str, Any]) -> dict[str, int]:
    def _d(a: str, b: str) -> int:
        x, y = int(row.get(a) or 0), int(row.get(b) or 0)
        if x <= 0 or y <= 0 or y < x:
            return -1
        return y - x

    return {
        "detection_latency_ms": _d("btc_cross_2pct_ms", "detection_ms"),
        "decision_latency_ms": _d("detection_ms", "decision_ms"),
        "opposite_close_latency_ms": _d("decision_ms", "opposite_close_intent_ms"),
        "barrier_latency_ms": _d("opposite_close_intent_ms", "barrier_passed_ms"),
        "intent_latency_ms": _d("barrier_passed_ms", "trend_intent_ms"),
        "order_ack_latency_ms": _d("trend_intent_ms", "order_ack_ms"),
        "protection_latency_ms": _d("order_ack_ms", "protection_ack_ms"),
        "total_capture_latency_ms": _d("btc_cross_2pct_ms", "protection_ack_ms"),
    }


def append_funnel(state_dir: Path | str | None, row: dict[str, Any]) -> None:
    if state_dir is None:
        return
    path = Path(state_dir) / "trend_latency.jsonl"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = dict(row)
        payload["latencies_ms"] = latencies_ms(row)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except Exception:
        return
