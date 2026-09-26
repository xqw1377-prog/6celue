"""POSITION CONTINUITY V1 — contract, exit adjudicator, handover, waitlist."""

from __future__ import annotations

import json
import time

import pytest

from engine.position_continuity.contract import (
    MR_NATIVE,
    TREND_HOLD,
    TREND_NATIVE,
    bind_open_lot,
    initial_management_mode,
)
from engine.position_continuity.exit_evaluator import (
    ExitReasonClass,
    ExitRequest,
    MarketSnapshot,
    evaluate_exit,
)
from engine.position_continuity.handover import HandoverEvidence, attempt_handover
from engine.position_continuity.shadow import audit_exit_request, continuity_enforce_enabled
from engine.position_continuity.waitlist import WaitlistBook


def _req(rc: str, *, active: bool = True) -> ExitRequest:
    return ExitRequest(
        exit_request_id="t1",
        position_contract_id="pc-1",
        requested_by="test",
        requested_reason="unit",
        exit_reason_class=rc,
        is_active_close=active,
    )


def test_origin_engine_immutable_after_handover():
    rec = bind_open_lot(
        symbol="ETHUSDT",
        side="LONG",
        origin_engine="MR",
        entry_price=100.0,
        stop_price=95.0,
    )
    ev = HandoverEvidence(
        portfolio_direction="UP",
        portfolio_regime="TREND_UP",
        structure_valid=True,
        btc_reversal_confirmed=False,
        exchange_position_confirmed=True,
        protective_stop_valid=True,
        data_quality="FRESH",
        evidence_snapshot_id="snap1",
    )
    res = attempt_handover(rec.contract, rec.state, ev)
    assert res.ok is True
    assert res.new_state is not None
    assert res.new_state.management_mode == TREND_HOLD
    assert rec.contract.origin_engine == "MR"


def test_handover_idempotent():
    rec = bind_open_lot(symbol="BTCUSDT", side="LONG", origin_engine="MR", entry_price=1.0, stop_price=0.9)
    ev = HandoverEvidence(
        portfolio_direction="UP",
        portfolio_regime="TREND_UP",
        structure_valid=True,
        exchange_position_confirmed=True,
        protective_stop_valid=True,
        data_quality="FRESH",
    )
    r1 = attempt_handover(rec.contract, rec.state, ev)
    assert r1.ok
    rec.state = r1.new_state  # type: ignore[assignment]
    r2 = attempt_handover(rec.contract, rec.state, ev)
    assert r2.ok is False
    assert r2.reason == "already_trend_hold"


def test_handover_rejects_stale_evidence():
    rec = bind_open_lot(symbol="BTCUSDT", side="LONG", origin_engine="MR", entry_price=1.0, stop_price=0.9)
    ev = HandoverEvidence(
        portfolio_direction="UP",
        portfolio_regime="TREND_UP",
        structure_valid=True,
        exchange_position_confirmed=True,
        protective_stop_valid=True,
        data_quality="STALE",
    )
    res = attempt_handover(rec.contract, rec.state, ev)
    assert res.ok is False
    assert "stale" in res.reason.lower() or "unknown" in res.reason.lower()


def test_contract_restart_roundtrip():
    rec = bind_open_lot(
        symbol="SOLUSDT",
        side="SHORT",
        origin_engine="TREND",
        entry_price=50.0,
        stop_price=52.0,
        existing_contract_id="fixed-id-99",
    )
    from engine.position_continuity.contract import PositionContinuityRecord

    blob = PositionContinuityRecord(contract=rec.contract, state=rec.state).to_dict()
    restored = PositionContinuityRecord.from_dict(blob)
    assert restored is not None
    assert restored.contract.position_contract_id == "fixed-id-99"
    assert restored.contract.origin_engine == "TREND"
    assert restored.state.management_mode == TREND_NATIVE


@pytest.mark.parametrize(
    "reason,verdict",
    [
        (ExitReasonClass.GHOST, "DENY"),
        (ExitReasonClass.MAX_HOLD, "DENY"),
        (ExitReasonClass.VOL_DECAY, "DENY"),
        (ExitReasonClass.RANK_DROP, "DENY"),
        (ExitReasonClass.STRUCTURAL_INVALIDATION, "ALLOW"),
        (ExitReasonClass.HARD_STOP, "ALLOW"),
        (ExitReasonClass.LIQUIDATION_SAFETY, "ALLOW"),
    ],
)
def test_trend_hold_exit_whitelist(reason: str, verdict: str):
    d = evaluate_exit(
        management_mode=TREND_HOLD,
        request=_req(reason),
        market=MarketSnapshot(data_quality="FRESH"),
    )
    assert d.verdict == verdict


def test_trader_and_agent_same_verdict_via_audit(monkeypatch, tmp_path):
    monkeypatch.setenv(
        "V5_POSITION_CONTINUITY_AUDIT_PATH",
        str(tmp_path / "position_continuity_audit.jsonl"),
    )
    kwargs = dict(
        management_mode=TREND_HOLD,
        position_contract_id="pc-2",
        requested_reason="ghost",
        exit_reason_class=ExitReasonClass.GHOST,
        market=MarketSnapshot(data_quality="FRESH"),
    )
    d1, _ = audit_exit_request(requested_by="trader", **kwargs)
    d2, _ = audit_exit_request(requested_by="agent", **kwargs)
    assert d1.verdict == d2.verdict == "DENY"


def test_stale_snapshot_hold_unknown_for_discretionary():
    d = evaluate_exit(
        management_mode=MR_NATIVE,
        request=_req(ExitReasonClass.GHOST),
        market=MarketSnapshot(data_quality="UNKNOWN"),
    )
    assert d.verdict == "HOLD_UNKNOWN"


def test_tighten_allowed_on_stale_but_not_loosen_exit():
    d = evaluate_exit(
        management_mode=TREND_HOLD,
        request=_req(ExitReasonClass.TIGHTEN_STOP, active=False),
        market=MarketSnapshot(data_quality="STALE"),
    )
    assert d.verdict == "HOLD_UNKNOWN"


def test_waitlist_expires_and_does_not_auto_revive(monkeypatch):
    wl = WaitlistBook(bar_ttl_ms=60_000)
    t0 = int(time.time() * 1000)
    c1 = wl.offer(symbol="ENAUSDT", side="LONG", as_of_ms=t0)
    assert c1.status == "WAITING"
    wl.advance_bar(as_of_ms=t0 + 180_000)
    c2 = wl.offer(symbol="ENAUSDT", side="LONG", as_of_ms=t0 + 180_000)
    assert c2.candidate_id != c1.candidate_id
    assert c1.status == "EXPIRED"
    active = wl.active_candidates(as_of_ms=t0 + 180_000)
    assert len(active) == 1
    assert active[0].candidate_id == c2.candidate_id


def test_waitlist_no_consume_without_slot_flow():
    wl = WaitlistBook()
    wl.offer(symbol="XMRUSDT", side="LONG")
    assert wl.consume("XMRUSDT", "LONG") is not None
    assert wl.consume("XMRUSDT", "LONG") is None


def test_initial_management_mode_from_origin():
    assert initial_management_mode("MR") == MR_NATIVE
    assert initial_management_mode("TREND") == TREND_NATIVE


def test_enforce_off_by_default():
    assert continuity_enforce_enabled() is False
