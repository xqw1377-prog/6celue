"""退出请求与实际成交来源采用事件流关联，保护触发不冒充主动退出。"""

from __future__ import annotations

import json

import pytest

from engine.position_continuity.contract import TREND_HOLD
from engine.position_continuity.exit_evaluator import ExitReasonClass, MarketSnapshot
from engine.position_continuity.shadow import (
    _EXECUTION_WRITTEN,
    _ORDER_BINDINGS_BY_COID,
    _ORDER_BINDINGS_BY_OID,
    _REQUEST_ROWS,
    audit_exit_request,
    bind_exit_request_order,
    record_exit_execution,
)


@pytest.fixture(autouse=True)
def _audit_file(monkeypatch, tmp_path):
    path = tmp_path / "continuity_exit.jsonl"
    monkeypatch.setenv("V5_POSITION_CONTINUITY_AUDIT_PATH", str(path))
    monkeypatch.setenv("V5_POSITION_CONTINUITY_SHADOW", "1")
    monkeypatch.setenv("V5_POSITION_CONTINUITY_ENFORCE", "0")
    _EXECUTION_WRITTEN.clear()
    _REQUEST_ROWS.clear()
    _ORDER_BINDINGS_BY_COID.clear()
    _ORDER_BINDINGS_BY_OID.clear()
    yield path
    _EXECUTION_WRITTEN.clear()
    _REQUEST_ROWS.clear()
    _ORDER_BINDINGS_BY_COID.clear()
    _ORDER_BINDINGS_BY_OID.clear()


def test_active_would_deny_request_links_to_actual_fill(_audit_file):
    decision, request = audit_exit_request(
        management_mode=TREND_HOLD,
        position_contract_id="pc-1",
        requested_by="trader",
        requested_reason="CLOSE_GHOST_GUARD",
        exit_reason_class=ExitReasonClass.GHOST,
        market=MarketSnapshot(data_quality="FRESH"),
        symbol="ETHUSDT",
        side="LONG",
    )
    assert decision.verdict == "DENY"
    assert request["would_deny"] is True
    assert request["actual_fill_status"] == "PENDING"

    bind_exit_request_order(
        exit_request_id=request["exit_request_id"],
        symbol="ETHUSDT",
        side="LONG",
        client_order_id="V5C_ETH_1",
    )
    fill = record_exit_execution(
        symbol="ETHUSDT",
        side="LONG",
        status="FILLED",
        execution_source="ACTIVE_EXIT_ORDER",
        exit_request_id=request["exit_request_id"],
        order_id=12,
        client_order_id="V5C_ETH_1",
        fill_price=101.0,
        fill_qty=2.0,
        fee_usd=0.12,
    )
    assert fill["would_deny"] is True
    assert fill["association_level"] == "EXACT"
    assert fill["protective_trigger"] is False
    assert fill["actual_fill_status"] == "FILLED"


def test_protective_stop_fill_has_no_active_exit_request(_audit_file):
    first = record_exit_execution(
        symbol="BTCUSDT",
        side="LONG",
        status="FILLED",
        execution_source="EXCHANGE_PROTECTIVE_STOP",
        order_id=99,
        client_order_id="V5S_BTC_1",
        fill_price=60000.0,
        fill_qty=0.01,
        fee_usd=0.3,
        realized_pnl_usd=-50.0,
        exchange_order_type="STOP_MARKET",
        original_exit_reason="exchange_protective_trigger",
    )
    duplicate = record_exit_execution(
        symbol="BTCUSDT",
        side="LONG",
        status="FILLED",
        execution_source="EXCHANGE_PROTECTIVE_STOP",
        order_id=99,
        client_order_id="V5S_BTC_1",
    )
    assert first["exit_request_id"] == ""
    assert first["would_deny"] is None
    assert first["association_level"] == "UNMATCHED"
    assert first["protective_trigger"] is True
    assert duplicate["duplicate"] is True

    rows = [
        json.loads(line)
        for line in _audit_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(rows) == 1
    assert rows[0]["execution_source"] == "EXCHANGE_PROTECTIVE_STOP"


def test_symbol_time_only_is_not_promoted_to_exact(_audit_file):
    _, request = audit_exit_request(
        management_mode=TREND_HOLD,
        position_contract_id="pc-restart",
        requested_by="trader",
        requested_reason="CLOSE_TIMEOUT",
        exit_reason_class=ExitReasonClass.MAX_HOLD,
        symbol="SOLUSDT",
        side="LONG",
    )
    _REQUEST_ROWS.clear()  # 模拟进程重启，内存关联丢失。

    fill = record_exit_execution(
        symbol="SOLUSDT",
        side="LONG",
        status="FILLED",
        execution_source="ACTIVE_EXIT_ORDER",
        client_order_id="V5C_SOL_2",
    )
    protective = record_exit_execution(
        symbol="SOLUSDT",
        side="LONG",
        status="FILLED",
        execution_source="EXCHANGE_PROTECTIVE_STOP",
        client_order_id="V5S_SOL_2",
    )
    assert fill["exit_request_id"] == ""
    assert fill["association_level"] == "UNMATCHED"
    assert request["exit_request_id"] in fill["candidate_exit_request_ids"]
    assert fill["would_deny"] is None
    assert protective["exit_request_id"] == ""
    assert protective["association_level"] == "UNMATCHED"


def test_order_binding_survives_restart_as_exact(_audit_file):
    _, request = audit_exit_request(
        management_mode=TREND_HOLD,
        position_contract_id="pc-exact",
        requested_by="trader",
        requested_reason="CLOSE_GHOST_GUARD",
        exit_reason_class=ExitReasonClass.GHOST,
        symbol="XRPUSDT",
        side="LONG",
    )
    bind_exit_request_order(
        exit_request_id=request["exit_request_id"],
        symbol="XRPUSDT",
        side="LONG",
        client_order_id="V5C_XRP_3",
    )
    _REQUEST_ROWS.clear()
    _ORDER_BINDINGS_BY_COID.clear()
    _ORDER_BINDINGS_BY_OID.clear()

    fill = record_exit_execution(
        symbol="XRPUSDT",
        side="LONG",
        status="FILLED",
        execution_source="ACTIVE_EXIT_ORDER",
        client_order_id="V5C_XRP_3",
    )
    assert fill["association_level"] == "EXACT"
    assert fill["exit_request_id"] == request["exit_request_id"]
    assert fill["would_deny"] is True


def test_unique_full_tuple_is_inferred_but_not_confirmed(_audit_file):
    _, request = audit_exit_request(
        management_mode=TREND_HOLD,
        position_contract_id="pc-inferred",
        requested_by="trader",
        requested_reason="CLOSE_GHOST_GUARD",
        exit_reason_class=ExitReasonClass.GHOST,
        symbol="ADAUSDT",
        side="SHORT",
        position_lifecycle_id="life-ada-1",
        requested_qty=20.0,
    )
    fill = record_exit_execution(
        symbol="ADAUSDT",
        side="SHORT",
        status="FILLED",
        execution_source="ACTIVE_EXIT_ORDER",
        client_order_id="V5C_ADA_NO_BINDING",
        position_lifecycle_id="life-ada-1",
        fill_qty=20.0,
    )
    assert fill["association_level"] == "INFERRED"
    assert fill["exit_request_id"] == ""
    assert fill["candidate_exit_request_ids"] == [request["exit_request_id"]]
    assert fill["would_deny"] is None
    assert fill["candidate_would_deny"] is True


def test_multiple_symbol_time_candidates_are_ambiguous(_audit_file):
    request_ids = []
    for reason in ("CLOSE_TIMEOUT", "CLOSE_GHOST_GUARD"):
        _, request = audit_exit_request(
            management_mode=TREND_HOLD,
            position_contract_id=f"pc-{reason}",
            requested_by="trader",
            requested_reason=reason,
            exit_reason_class=ExitReasonClass.GHOST,
            symbol="DOGEUSDT",
            side="LONG",
        )
        request_ids.append(request["exit_request_id"])
    fill = record_exit_execution(
        symbol="DOGEUSDT",
        side="LONG",
        status="FILLED",
        execution_source="ACTIVE_EXIT_ORDER",
        client_order_id="V5C_DOGE_NO_BINDING",
    )
    assert fill["association_level"] == "AMBIGUOUS"
    assert set(fill["candidate_exit_request_ids"]) == set(request_ids)
    assert fill["exit_request_id"] == ""
    assert fill["would_deny"] is None
