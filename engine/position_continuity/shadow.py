"""Shadow audit for exit requests; ENFORCE gates active closes when enabled."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from engine.position_continuity.exit_evaluator import ExitDecision, ExitRequest, MarketSnapshot, evaluate_exit

_LOCK = threading.Lock()
_EXECUTION_WRITTEN: set[str] = set()
_REQUEST_ROWS: dict[str, dict[str, Any]] = {}
_ORDER_BINDINGS_BY_COID: dict[str, dict[str, Any]] = {}
_ORDER_BINDINGS_BY_OID: dict[int, dict[str, Any]] = {}
_METRICS: dict[str, int] = {
    "exit_requests": 0,
    "denied": 0,
    "hold_unknown": 0,
    "allowed": 0,
    "illegal_by_module": 0,
}


def _env_truthy(name: str, default: str) -> bool:
    return str(os.environ.get(name, default) or default).strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def continuity_shadow_enabled() -> bool:
    return _env_truthy("V5_POSITION_CONTINUITY_SHADOW", "1")


def continuity_enforce_enabled() -> bool:
    return _env_truthy("V5_POSITION_CONTINUITY_ENFORCE", "0")


def _audit_path() -> Path:
    raw = os.environ.get("V5_POSITION_CONTINUITY_AUDIT_PATH", "")
    if raw:
        return Path(raw)
    return Path(os.environ.get("V5_STATE_DIR", "state_live")) / "position_continuity_audit.jsonl"


def _append_audit_row(row: dict[str, Any]) -> None:
    p = _audit_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _execution_event_id(
    *, symbol: str, order_id: int, client_order_id: str, status: str
) -> str:
    execution_key = str(client_order_id or "").strip() or str(int(order_id or 0))
    key = "|".join(
        [
            str(symbol or "").upper(),
            execution_key,
            str(status or "").upper(),
        ]
    )
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"v5-exit-execution:{key}"))


def audit_exit_request(
    *,
    management_mode: str,
    position_contract_id: str,
    requested_by: str,
    requested_reason: str,
    exit_reason_class: str,
    market: MarketSnapshot | None = None,
    is_active_close: bool = True,
    symbol: str = "",
    side: str = "",
    position_lifecycle_id: str = "",
    requested_qty: float = 0.0,
) -> tuple[ExitDecision, dict[str, Any]]:
    """Log every exit request; optionally block when ENFORCE=1."""
    req = ExitRequest(
        exit_request_id=str(uuid.uuid4()),
        position_contract_id=str(position_contract_id or ""),
        requested_by=str(requested_by or "unknown"),
        requested_reason=str(requested_reason or ""),
        exit_reason_class=str(exit_reason_class or "unknown"),
        is_active_close=bool(is_active_close),
    )
    decision = evaluate_exit(management_mode=management_mode, request=req, market=market)
    row = {
        "record_type": "EXIT_REQUEST",
        "ts_ms": int(time.time() * 1000),
        "exit_request_id": req.exit_request_id,
        "position_contract_id": req.position_contract_id,
        "requested_by": req.requested_by,
        "requested_reason": req.requested_reason,
        "exit_reason_class": req.exit_reason_class,
        "is_active_close": req.is_active_close,
        "decision": decision.verdict,
        "decision_reason": decision.decision_reason,
        "management_mode": decision.management_mode,
        "symbol": str(symbol or "").upper(),
        "side": str(side or "").upper(),
        "position_lifecycle_id": str(position_lifecycle_id or req.position_contract_id),
        "requested_qty": abs(float(requested_qty or 0.0)),
        "snapshot_as_of": int((market or MarketSnapshot()).snapshot_as_of_ms or 0),
        "snapshot_hash": str((market or MarketSnapshot()).snapshot_hash or ""),
        "enforce": continuity_enforce_enabled(),
        "shadow": continuity_shadow_enabled(),
        "would_deny": (
            continuity_shadow_enabled()
            and not continuity_enforce_enabled()
            and decision.verdict in {"DENY", "HOLD_UNKNOWN"}
        ),
        "actual_fill_status": "PENDING" if is_active_close else "NOT_APPLICABLE",
        "execution_source": "",
        "protective_trigger": False,
    }
    with _LOCK:
        _REQUEST_ROWS[req.exit_request_id] = dict(row)
        _METRICS["exit_requests"] += 1
        if decision.verdict == "DENY":
            _METRICS["denied"] += 1
            _METRICS["illegal_by_module"] += 1
        elif decision.verdict == "HOLD_UNKNOWN":
            _METRICS["hold_unknown"] += 1
        else:
            _METRICS["allowed"] += 1
        if continuity_shadow_enabled():
            try:
                p = _audit_path()
                _append_audit_row(row)
            except Exception:
                pass
    return decision, row


def bind_exit_request_order(
    *,
    exit_request_id: str,
    symbol: str,
    client_order_id: str,
    order_id: int = 0,
    side: str = "",
    position_lifecycle_id: str = "",
    quantity: float = 0.0,
) -> dict[str, Any]:
    """将主动退出请求与交易所订单键绑定；后续成交只有命中该绑定才是 EXACT。"""
    request_id = str(exit_request_id or "").strip()
    coid = str(client_order_id or "").strip()
    oid = int(order_id or 0)
    row = {
        "record_type": "EXIT_REQUEST_ORDER_BINDING",
        "ts_ms": int(time.time() * 1000),
        "exit_request_id": request_id,
        "symbol": str(symbol or "").upper(),
        "side": str(side or "").upper(),
        "client_order_id": coid,
        "order_id": oid,
        "position_lifecycle_id": str(position_lifecycle_id or ""),
        "quantity": abs(float(quantity or 0.0)),
    }
    if not request_id or (not coid and oid <= 0):
        return {**row, "binding_status": "INVALID"}
    with _LOCK:
        if coid:
            _ORDER_BINDINGS_BY_COID[coid] = dict(row)
        if oid > 0:
            _ORDER_BINDINGS_BY_OID[oid] = dict(row)
        if continuity_shadow_enabled():
            try:
                _append_audit_row(row)
            except Exception:
                pass
    return {**row, "binding_status": "BOUND"}


def _load_binding_from_disk(client_order_id: str, order_id: int) -> dict[str, Any]:
    p = _audit_path()
    if not p.is_file():
        return {}
    match: dict[str, Any] = {}
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row.get("record_type") != "EXIT_REQUEST_ORDER_BINDING":
                continue
            if client_order_id and str(row.get("client_order_id") or "") == client_order_id:
                match = row
            elif order_id > 0 and int(row.get("order_id") or 0) == order_id:
                match = row
    except Exception:
        return {}
    return match


def record_exit_execution(
    *,
    symbol: str,
    status: str,
    execution_source: str,
    exit_request_id: str = "",
    side: str = "",
    order_id: int = 0,
    client_order_id: str = "",
    fill_price: float = 0.0,
    fill_qty: float = 0.0,
    fee_usd: float = 0.0,
    realized_pnl_usd: float = 0.0,
    exchange_order_type: str = "",
    trigger_price: float = 0.0,
    original_exit_reason: str = "",
    position_lifecycle_id: str = "",
) -> dict[str, Any]:
    """记录实际成交/未成交结果；保护止损成交允许没有主动退出请求。"""
    status_u = str(status or "UNKNOWN").upper()
    source = str(execution_source or "UNKNOWN").upper()
    eid = _execution_event_id(
        symbol=symbol,
        order_id=order_id,
        client_order_id=client_order_id,
        status=status_u,
    )
    with _LOCK:
        if eid in _EXECUTION_WRITTEN:
            return {"execution_event_id": eid, "duplicate": True}
        resolved_request_id = ""
        request: dict[str, Any] = {}
        association_level = "UNMATCHED"
        candidate_ids: list[str] = []
        binding = (
            _ORDER_BINDINGS_BY_COID.get(str(client_order_id or ""))
            or _ORDER_BINDINGS_BY_OID.get(int(order_id or 0))
            or _load_binding_from_disk(str(client_order_id or ""), int(order_id or 0))
        )
        if binding:
            bound_request_id = str(binding.get("exit_request_id") or "")
            request = _REQUEST_ROWS.get(bound_request_id, {})
            if not request:
                try:
                    for line in _audit_path().read_text(encoding="utf-8").splitlines():
                        candidate = json.loads(line)
                        if (
                            candidate.get("record_type") == "EXIT_REQUEST"
                            and candidate.get("exit_request_id") == bound_request_id
                        ):
                            request = candidate
                            break
                except Exception:
                    request = {}
            if request:
                resolved_request_id = bound_request_id
                association_level = "EXACT"

        # 没有订单键绑定时，只生成候选；不得把 symbol+时间硬拼为确定归因。
        if not request and source == "ACTIVE_EXIT_ORDER":
            cutoff_ms = int(time.time() * 1000) - 15 * 60 * 1000
            candidates = [
                row
                for row in _REQUEST_ROWS.values()
                if str(row.get("symbol") or "").upper() == str(symbol or "").upper()
                and int(row.get("ts_ms") or 0) >= cutoff_ms
            ]
            if not candidates:
                p = _audit_path()
                if p.is_file():
                    try:
                        for line in p.read_text(encoding="utf-8").splitlines():
                            row = json.loads(line)
                            if (
                                row.get("record_type") == "EXIT_REQUEST"
                                and str(row.get("symbol") or "").upper()
                                == str(symbol or "").upper()
                                and int(row.get("ts_ms") or 0) >= cutoff_ms
                            ):
                                candidates.append(row)
                    except Exception:
                        candidates = []
            if candidates:
                candidate_ids = [str(x.get("exit_request_id") or "") for x in candidates]
                lifecycle = str(position_lifecycle_id or "")
                qty = abs(float(fill_qty or 0.0))
                strict = [
                    x
                    for x in candidates
                    if lifecycle
                    and str(x.get("position_lifecycle_id") or "") == lifecycle
                    and qty > 0
                    and abs(float(x.get("requested_qty") or 0.0) - qty) <= max(1e-9, qty * 1e-6)
                    and (not side or str(x.get("side") or "").upper() == str(side).upper())
                ]
                if len(strict) == 1:
                    request = strict[0]
                    association_level = "INFERRED"
                elif len(candidates) > 1:
                    association_level = "AMBIGUOUS"
        row = {
            "record_type": "EXIT_EXECUTION",
            "ts_ms": int(time.time() * 1000),
            "execution_event_id": eid,
            "exit_request_id": resolved_request_id,
            "association_level": association_level,
            "candidate_exit_request_ids": candidate_ids,
            "position_contract_id": str(request.get("position_contract_id") or ""),
            "symbol": str(symbol or request.get("symbol") or "").upper(),
            "side": str(side or request.get("side") or "").upper(),
            "original_exit_reason": str(
                original_exit_reason or request.get("requested_reason") or ""
            ),
            "exit_reason_class": str(request.get("exit_reason_class") or ""),
            "management_mode": str(request.get("management_mode") or "UNKNOWN"),
            "would_deny": (
                bool(request.get("would_deny", False))
                if association_level == "EXACT"
                else None
            ),
            "candidate_would_deny": (
                bool(request.get("would_deny", False))
                if association_level == "INFERRED"
                else None
            ),
            "actual_fill_status": status_u,
            "execution_source": source,
            "protective_trigger": source.startswith("EXCHANGE_PROTECTIVE_"),
            "order_id": int(order_id or 0),
            "client_order_id": str(client_order_id or ""),
            "exchange_order_type": str(exchange_order_type or "").upper(),
            "trigger_price": float(trigger_price or 0.0),
            "fill_price": float(fill_price or 0.0),
            "fill_qty": float(fill_qty or 0.0),
            "fee_usd": float(fee_usd or 0.0),
            "realized_pnl_usd": float(realized_pnl_usd or 0.0),
            "shadow": continuity_shadow_enabled(),
            "enforce": continuity_enforce_enabled(),
        }
        if continuity_shadow_enabled():
            try:
                # 重启后按 execution_event_id 磁盘去重。
                p = _audit_path()
                if p.is_file():
                    for line in p.read_text(encoding="utf-8").splitlines():
                        if eid in line:
                            try:
                                if json.loads(line).get("execution_event_id") == eid:
                                    _EXECUTION_WRITTEN.add(eid)
                                    return {"execution_event_id": eid, "duplicate": True}
                            except Exception:
                                continue
                _append_audit_row(row)
            except Exception:
                return row
        _EXECUTION_WRITTEN.add(eid)
        return row


def shadow_metrics() -> dict[str, int]:
    with _LOCK:
        return dict(_METRICS)


def continuity_blocks_active_close(decision: ExitDecision) -> bool:
    if not continuity_enforce_enabled():
        return False
    return decision.verdict in {"DENY", "HOLD_UNKNOWN"}
