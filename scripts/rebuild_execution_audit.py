import argparse
import json
import time
from pathlib import Path


def _load_state(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        obj, _ = json.JSONDecoder().raw_decode(raw.lstrip())
        return obj if isinstance(obj, dict) else {}


def _append(events: list[dict], *, ts: float, stage: str, event: str, symbol: str, side: str, reason: str = "", client_order_id: str = "", order_id: int = 0, lifecycle: str = "") -> None:
    events.append(
        {
            "ts": float(ts),
            "stage": str(stage),
            "event": str(event),
            "symbol": str(symbol),
            "side": str(side),
            "reason": str(reason)[:4000],
            "client_order_id": str(client_order_id)[:128],
            "order_id": int(order_id or 0),
            "position_lifecycle_id": str(lifecycle)[:128],
        }
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Backfill execution_events from existing signals/trades")
    ap.add_argument("--state", type=str, default="state_live/state.json")
    ap.add_argument("--out", type=str, default="")
    ap.add_argument("--replace", action="store_true", help="replace existing execution_events")
    args = ap.parse_args()

    p = Path(args.state)
    state = _load_state(p)
    existing = list(state.get("execution_events") or [])
    rebuilt: list[dict] = [] if args.replace else list(existing)

    # 1) From signals: executed/rejected gate outcomes
    for s in (state.get("signals") or []):
        sym = str(s.get("symbol") or "").upper().strip()
        if not sym:
            continue
        ts = float(s.get("timestamp") or time.time())
        side = str(s.get("side") or "").upper().strip()
        action = str(s.get("action") or "").lower().strip()
        coid = str(s.get("client_order_id") or "").strip()
        oid = int(s.get("order_id") or 0)
        reason = str(s.get("reject_reason") or "").strip()
        if action == "executed":
            _append(
                rebuilt,
                ts=ts,
                stage="signal",
                event="INTENT_CREATED",
                symbol=sym,
                side=side,
                reason="backfill_from_signal_executed",
                client_order_id=coid,
                order_id=oid,
                lifecycle=coid,
            )
        elif action == "rejected":
            _append(
                rebuilt,
                ts=ts,
                stage="gate",
                event="GATE_BLOCKED",
                symbol=sym,
                side=side,
                reason=reason or "backfill_from_signal_rejected",
                client_order_id=coid,
                order_id=oid,
                lifecycle=coid,
            )

    # 2) From trades: closed lifecycle
    for t in (state.get("trades") or []):
        sym = str(t.get("symbol") or "").upper().strip()
        if not sym:
            continue
        side = str(t.get("side") or "").upper().strip()
        open_coid = str(t.get("open_client_order_id") or "").strip()
        close_coid = str(t.get("close_client_order_id") or "").strip() or str(t.get("client_order_id") or "").strip()
        lifecycle = open_coid or str(t.get("position_lifecycle_id") or "").strip() or close_coid
        closed_at = float(t.get("closed_at") or time.time())
        order_id = int(t.get("order_id") or 0)
        _append(
            rebuilt,
            ts=closed_at,
            stage="position",
            event="POSITION_CLOSED",
            symbol=sym,
            side=side,
            reason=str(t.get("signal_type") or "backfill_from_trade"),
            client_order_id=close_coid,
            order_id=order_id,
            lifecycle=lifecycle,
        )

    # Deduplicate by core identity
    seen: set[tuple] = set()
    uniq: list[dict] = []
    for e in sorted(rebuilt, key=lambda x: float(x.get("ts") or 0.0)):
        k = (
            str(e.get("event") or ""),
            str(e.get("symbol") or ""),
            str(e.get("client_order_id") or ""),
            str(e.get("position_lifecycle_id") or ""),
            int(e.get("order_id") or 0),
            round(float(e.get("ts") or 0.0), 3),
        )
        if k in seen:
            continue
        seen.add(k)
        uniq.append(e)

    state["execution_events"] = uniq
    out = Path(str(args.out).strip() or str(p))
    out.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "state_path": str(p),
                "output_path": str(out),
                "execution_events_before": len(existing),
                "execution_events_after": len(uniq),
                "mode": "replace" if args.replace else "merge",
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()

