"""P0-B2-A-LIVE: event_state boot invariant, G-PERM-6 fail-closed, shadow coverage."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from dashboard.state import EventState, read_event_state, write_event_state
from engine.live.boot_governance import (
    BootEventStateError,
    assert_p0a_trend_hold_on_boot,
    restore_event_state_on_boot,
    unknown_event_state,
)
from engine.live.exec_safety import event_mode_blocks_opens
from engine.live.helpers import _maybe_reset_event_state_on_boot
from engine.permission.fail_closed import (
    LEGACY_FALLBACK_FORBIDDEN,
    REASON_PRODUCER_UNAVAILABLE,
    permission_or_hold,
)
from engine.permission.producer import produce_open_permission
from engine.permission.shadow import DIFF_UNEXPLAINED, summarize_open_permission_shadow
from engine.permission.snapshot import build_policy_context
from engine.permission.types import (
    FAMILY_MR_EDGE,
    STATE_ALLOW,
    STATE_HOLD,
    MarketSnapshot,
    OpenCandidate,
    OpenPermission,
)


def test_missing_event_state_is_unknown_not_normal(tmp_path):
    es = read_event_state(state_dir=tmp_path)
    assert es.mode == "UNKNOWN"
    assert es.reason == "EVENT_STATE_MISSING"
    assert not (tmp_path / "event_state.json").exists()


def test_corrupt_event_state_is_unknown_and_does_not_overwrite(tmp_path):
    p = tmp_path / "event_state.json"
    p.write_text("{not-json", encoding="utf-8")
    es = read_event_state(state_dir=tmp_path)
    assert es.mode == "UNKNOWN"
    assert "UNREADABLE" in es.reason
    assert p.read_text(encoding="utf-8") == "{not-json"


def test_boot_restore_preserves_reduce_only(tmp_path):
    write_event_state(
        EventState(mode="REDUCE_ONLY", reason="operator_freeze", requested_by="operator"),
        state_dir=tmp_path,
    )
    sw = SimpleNamespace(_state=SimpleNamespace(event_state=EventState(mode="NORMAL")))
    es = restore_event_state_on_boot(state_dir=tmp_path, state_writer=sw)
    assert es.mode == "REDUCE_ONLY"
    assert es.reason == "operator_freeze"
    assert sw._state.event_state.mode == "REDUCE_ONLY"
    disk = read_event_state(state_dir=tmp_path)
    assert disk.mode == "REDUCE_ONLY"


def test_boot_missing_refuses_start(tmp_path):
    with pytest.raises(BootEventStateError, match="EVENT_STATE_MISSING"):
        restore_event_state_on_boot(state_dir=tmp_path)


def test_reset_on_boot_flag_does_not_write_normal(tmp_path, monkeypatch):
    write_event_state(
        EventState(mode="PANIC_EXIT", reason="manual", requested_by="operator"),
        state_dir=tmp_path,
    )
    monkeypatch.setenv("V5_RESET_EVENT_STATE_ON_BOOT", "1")
    _maybe_reset_event_state_on_boot(state_dir=tmp_path)
    assert read_event_state(state_dir=tmp_path).mode == "PANIC_EXIT"


def test_trend_boot_requires_paired_cutover_flags(monkeypatch):
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "0")
    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "0")
    assert_p0a_trend_hold_on_boot()
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "1")
    with pytest.raises(BootEventStateError, match="TREND flag mismatch"):
        assert_p0a_trend_hold_on_boot()
    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "1")
    assert_p0a_trend_hold_on_boot()


def test_unknown_event_mode_blocks_opens():
    blocked, why = event_mode_blocks_opens(event_mode="UNKNOWN")
    assert blocked is True
    assert "UNKNOWN" in why
    ok, _ = event_mode_blocks_opens(event_mode="NORMAL")
    assert ok is False


def test_illegal_event_mode_is_unknown_fail_closed(tmp_path):
    p = tmp_path / "event_state.json"
    p.write_text('{"mode": "SOMETHING_BROKEN", "reason": "junk"}', encoding="utf-8")
    es = read_event_state(state_dir=tmp_path)
    assert es.mode == "UNKNOWN"
    assert "UNKNOWN_MODE" in es.reason
    assert "SOMETHING_BROKEN" in p.read_text(encoding="utf-8")
    with pytest.raises(BootEventStateError):
        restore_event_state_on_boot(state_dir=tmp_path)
    blocked, why = event_mode_blocks_opens(event_mode="SOMETHING_BROKEN")
    assert blocked is True
    assert "UNKNOWN" in why or "SOMETHING_BROKEN" in why


def test_unknown_on_disk_blocks_opens(tmp_path):
    blocked, why = event_mode_blocks_opens(event_mode="NORMAL", state_dir=tmp_path)
    assert blocked is True
    assert "UNKNOWN" in why


def test_g_perm_6_producer_exception_is_hold_not_legacy(monkeypatch):
    assert LEGACY_FALLBACK_FORBIDDEN is True
    src = open(Path("engine/permission/fail_closed.py"), encoding="utf-8").read()
    assert "check_open" not in src
    assert "from engine.orthogonal" not in src

    def _boom(*_a, **_k):
        raise RuntimeError("producer down")

    monkeypatch.setattr("engine.permission.fail_closed.produce_open_permission", _boom)
    snap = MarketSnapshot(snapshot_id="s1", guard_state="DIRECTIONAL_UP", mr_long_supported=True)
    cand = OpenCandidate(candidate_id="c1", symbol="ETHUSDT", side="LONG", engine_source="MR")
    policy = build_policy_context(aligned_mr_enabled=True)
    perm = permission_or_hold(snap, cand, policy)
    assert perm.state == STATE_HOLD
    assert REASON_PRODUCER_UNAVAILABLE in perm.reasons
    assert perm.is_executable_allow() is False


def test_g_perm_6_invalid_proof_is_hold():
    snap = MarketSnapshot(
        snapshot_id="s1",
        guard_state="DIRECTIONAL_UP",
        mr_premise="BROKEN",
        mr_lean="UP",
        blocked_side="SHORT",
        mr_long_supported=True,
    )
    cand = OpenCandidate(candidate_id="c1", symbol="ETHUSDT", side="LONG", engine_source="MR")
    policy = build_policy_context(aligned_mr_enabled=True)
    real = produce_open_permission(snap, cand, policy)
    assert real.state == STATE_ALLOW
    forged = OpenPermission(
        state=STATE_ALLOW,
        family=FAMILY_MR_EDGE,
        side="LONG",
        evidence=real.evidence,
        reasons=real.reasons,
        permission_id="forged",
    )
    assert forged.is_executable_allow() is False
    # Consumer path: ALLOW without matching id is not used as live grant.
    held = permission_or_hold(snap, cand, policy)
    assert held.has_producer_proof() is True
    assert held.state in {STATE_ALLOW, STATE_HOLD}


def test_shadow_coverage_rejects_match_percentage():
    rows = [
        {
            "family": "MR_EDGE",
            "side": "LONG",
            "producer_state": "ALLOW",
            "legacy_state": "ALLOW",
            "diff_class": "MATCH",
            "producer_reasons": ["MR_EVIDENCE_SIDE_SUPPORTED"],
        },
        {
            "family": "MR_EDGE",
            "side": "SHORT",
            "producer_state": "DENY",
            "legacy_state": "DENY",
            "diff_class": "MATCH",
            "producer_reasons": ["MR_SIDE_UNSUPPORTED"],
        },
        {
            "family": "ALIGNED_PULLBACK",
            "side": "LONG",
            "producer_state": "ALLOW",
            "legacy_state": "ALLOW",
            "diff_class": "EXPECTED_FAMILY_RECLASS",
            "producer_reasons": ["ALIGNED_PULLBACK_IDENTITY"],
        },
    ]
    rep = summarize_open_permission_shadow(rows=rows)
    assert rep["unexplained"] == 0
    assert rep["coverage"]["mr_edge_long_allow"] is True
    assert rep["coverage"]["mr_edge_deny"] is True
    assert rep["coverage"]["trend_hold"] is False
    assert rep["mr_shadow_ready"] is False  # missing SHORT ALLOW
    assert rep["cutover_allowed"] is False
    mixed = list(rows)
    mixed.append({"family": "MR_EDGE", "side": "LONG", "producer_state": "ALLOW", "legacy_state": "DENY", "diff_class": DIFF_UNEXPLAINED, "producer_reasons": []})
    bad = summarize_open_permission_shadow(rows=mixed)
    assert bad["unexplained"] == 1
    assert bad["mr_shadow_ready"] is False


def test_restart_script_must_not_delete_event_state():
    text = Path("scripts/restart_live14.ps1").read_text(encoding="utf-8")
    assert 'Remove-Item -Force (Join-Path $env:V5_STATE_DIR "event_state.json")' not in text
    assert "preserving event_state" in text
    cli = Path("engine/live/cli.py").read_text(encoding="utf-8")
    assert 'DASHBOARD_STATE_DIR / "event_state.json"' not in cli
    start = Path("scripts/start_live14.ps1").read_text(encoding="utf-8")
    assert "UNKNOWN != NORMAL" in start
    assert "TREND flag mismatch" in start
    assert "directional permission remains mandatory" in start


def test_unknown_factory_is_not_normal():
    es = unknown_event_state(reason="EVENT_STATE_MISSING")
    assert es.mode != "NORMAL"
    assert es.mode == "UNKNOWN"
