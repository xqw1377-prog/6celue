"""P0-B2-A: shadow OpenPermission producer. No live cutover. No TREND ALLOW."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from engine.orthogonal.directional_guard import (
    ALIGNED_MR_MODE,
    GUARD_UP,
    DirectionalGuardManager,
    GuardSnapshot,
    check_open,
)
from engine.permission.family import classify_open_family
from engine.permission.invariants import (
    LEGAL_DOWNSTREAM,
    NON_MINT_SOURCES,
    apply_downstream_transition,
    source_can_mint_allow,
    transition_is_legal,
)
from engine.permission.producer import produce_open_permission
from engine.permission.shadow import (
    DIFF_EXPECTED_FAMILY_RECLASS,
    DIFF_EXPECTED_TREND_HOLD,
    DIFF_MATCH,
    classify_shadow_diff,
)
from engine.permission.snapshot import (
    build_policy_context,
    market_snapshot_from_guard,
    snapshot_id_from_facts,
)
from engine.permission.types import (
    FAMILY_ALIGNED_PULLBACK,
    FAMILY_FAST_PROBE,
    FAMILY_MR_EDGE,
    FAMILY_TREND_CONTINUATION,
    MINT_SOURCE_PRODUCER,
    REASON_FAST_PROBE_ENTRY_DISABLED,
    REASON_TEV_NOT_VALIDATED,
    REASON_TREND_POLICY_FROZEN,
    STATE_ALLOW,
    STATE_DENY,
    STATE_HOLD,
    MarketSnapshot,
    OpenCandidate,
    OpenEvidence,
    OpenPermission,
    PolicyContext,
)


def _policy(**kw) -> PolicyContext:
    return build_policy_context(aligned_mr_enabled=kw.get("aligned_mr_enabled", True))


def _cand(**kw) -> OpenCandidate:
    return OpenCandidate(
        candidate_id=kw.get("candidate_id", "ETHUSDT|t|LONG|MR|-|0"),
        symbol=kw.get("symbol", "ETHUSDT"),
        side=kw.get("side", "LONG"),
        engine_source=kw.get("engine_source", "MR"),
        entry_mode=kw.get("entry_mode", ""),
        trend_candidate=kw.get("trend_candidate", False),
        trend_strength=kw.get("trend_strength", ""),
    )


def _snap(**kw) -> MarketSnapshot:
    base = dict(
        snapshot_id="snap1",
        guard_state=GUARD_UP,
        mr_premise="BROKEN",
        mr_lean="UP",
        blocked_side="SHORT",
        mr_long_supported=True,
        mr_short_supported=False,
        grants_trend_candidate=False,
        event_mode="NORMAL",
        disable_new_opens=False,
    )
    base.update(kw)
    if "snapshot_id" not in kw:
        base["snapshot_id"] = snapshot_id_from_facts(
            guard_state=str(base["guard_state"]),
            mr_premise=str(base["mr_premise"]),
            mr_lean=str(base["mr_lean"]),
            blocked_side=str(base["blocked_side"]),
            mr_long_supported=bool(base["mr_long_supported"]),
            mr_short_supported=bool(base["mr_short_supported"]),
            event_mode=str(base["event_mode"]),
            disable_new_opens=bool(base["disable_new_opens"]),
            grants_trend_candidate=bool(base["grants_trend_candidate"]),
            quality_ok=bool(base.get("quality_ok", True)),
            quality_reason=str(base.get("quality_reason", "") or ""),
            capacity_ok=bool(base.get("capacity_ok", True)),
            capacity_reason=str(base.get("capacity_reason", "") or ""),
            portfolio_ok=bool(base.get("portfolio_ok", True)),
            portfolio_reason=str(base.get("portfolio_reason", "") or ""),
            max_notional=float(base.get("max_notional", 0.0) or 0.0),
            max_leverage=float(base.get("max_leverage", 0.0) or 0.0),
            size_multiplier=float(base.get("size_multiplier", 1.0) or 1.0),
            position_slots=int(base.get("position_slots", 0) or 0),
        )
    return MarketSnapshot(**base)


def test_producer_source_is_not_legacy_gates():
    import engine.permission.producer as mod

    src = open(mod.__file__, encoding="utf-8").read()
    for banned in (
        "check_open",
        "evaluate_trend_permission",
        "evaluate_new_open",
        "acquire_open_permit",
        "last_mile",
        "place_market_order",
        "setLeverage",
        "set_leverage",
    ):
        assert banned not in src


def test_only_producer_can_mint_allow():
    assert source_can_mint_allow(MINT_SOURCE_PRODUCER) is True
    for src in NON_MINT_SOURCES:
        assert source_can_mint_allow(src) is False


def test_downstream_transitions():
    assert transition_is_legal(STATE_ALLOW, STATE_DENY)
    assert transition_is_legal(STATE_ALLOW, STATE_HOLD)
    assert transition_is_legal(STATE_HOLD, STATE_DENY)
    assert not transition_is_legal(STATE_HOLD, STATE_ALLOW)
    assert not transition_is_legal(STATE_DENY, STATE_ALLOW)
    assert not transition_is_legal(STATE_DENY, STATE_HOLD)
    with pytest.raises(ValueError, match="ILLEGAL_PERMISSION_UPGRADE"):
        apply_downstream_transition(STATE_HOLD, STATE_ALLOW)
    with pytest.raises(ValueError, match="ILLEGAL_PERMISSION_UPGRADE"):
        apply_downstream_transition(STATE_DENY, STATE_ALLOW)
    for pair in LEGAL_DOWNSTREAM:
        assert apply_downstream_transition(*pair) == pair[1]


def test_hand_built_allow_is_not_executable():
    raw = OpenPermission(state=STATE_ALLOW, family=FAMILY_MR_EDGE, side="LONG")
    assert raw.has_integrity_checksum() is False
    assert raw.has_producer_proof() is False
    assert raw.is_executable_allow() is False
    fake = OpenPermission(
        state=STATE_ALLOW,
        family=FAMILY_MR_EDGE,
        side="LONG",
        evidence=OpenEvidence(
            snapshot_id="x",
            candidate_id="y",
            config_revision="z",
            producer_revision="hand-built",
        ),
        permission_id="deadbeef",
    )
    assert fake.is_executable_allow() is False


def test_forged_valid_checksum_is_not_provenance():
    from engine.permission.fail_closed import permission_or_hold
    from engine.permission.invariants import compute_permission_id

    cand = _cand()
    policy = _policy()
    live = _snap(quality_ok=False)
    fake_facts = _snap(quality_ok=True)
    minted = produce_open_permission(fake_facts, cand, policy)
    assert minted.state == STATE_ALLOW
    assert minted.has_integrity_checksum() is True
    clone = OpenPermission(
        state=minted.state,
        family=minted.family,
        side=minted.side,
        constraints=minted.constraints,
        evidence=minted.evidence,
        reasons=minted.reasons,
        permission_id=compute_permission_id(minted),
    )
    assert clone.has_integrity_checksum() is True
    assert clone.is_executable_allow() is False
    assert clone.is_executable_allow(live, cand, policy) is False
    fresh = permission_or_hold(live, cand, policy)
    assert fresh.state == STATE_DENY
    assert minted.is_executable_allow(fake_facts, cand, policy) is True


def test_trend_strong_candidate_is_hold():
    perm = produce_open_permission(
        _snap(grants_trend_candidate=True),
        _cand(
            engine_source="TREND",
            entry_mode="TREND_CONTINUATION",
            trend_candidate=True,
            trend_strength="STRONG",
            candidate_id="ETHUSDT|TREND_CONTINUATION|LONG|TREND|TREND_CONTINUATION|1",
        ),
        _policy(),
    )
    assert perm.family == FAMILY_TREND_CONTINUATION
    assert perm.state == STATE_HOLD
    assert REASON_TREND_POLICY_FROZEN in perm.reasons
    assert REASON_TEV_NOT_VALIDATED in perm.reasons
    assert perm.has_integrity_checksum() is True
    assert perm.is_executable_allow() is False


def test_fast_probe_candidate_is_hold():
    perm = produce_open_permission(
        _snap(grants_trend_candidate=True),
        _cand(
            engine_source="TREND",
            entry_mode="FAST_PROBE",
            trend_candidate=True,
            side="SHORT",
            candidate_id="AVAXUSDT|FAST_PROBE|SHORT|TREND|FAST_PROBE|1",
        ),
        _policy(),
    )
    assert perm.family == FAMILY_FAST_PROBE
    assert perm.state == STATE_HOLD
    assert REASON_FAST_PROBE_ENTRY_DISABLED in perm.reasons
    assert REASON_TREND_POLICY_FROZEN in perm.reasons
    assert perm.is_executable_allow() is False


def test_aligned_is_own_family_not_mr_edge():
    perm = produce_open_permission(
        _snap(),
        _cand(entry_mode=ALIGNED_MR_MODE, engine_source="MR"),
        _policy(aligned_mr_enabled=True),
    )
    assert perm.family == FAMILY_ALIGNED_PULLBACK
    assert FAMILY_MR_EDGE != perm.family
    assert perm.state == STATE_ALLOW
    assert perm.is_executable_allow() is False
    assert perm.is_executable_allow(_snap(), _cand(entry_mode=ALIGNED_MR_MODE, engine_source="MR"), _policy(aligned_mr_enabled=True)) is True


def test_mr_edge_allow_from_evidence():
    perm = produce_open_permission(
        _snap(),
        _cand(engine_source="MR", entry_mode=""),
        _policy(),
    )
    assert perm.family == FAMILY_MR_EDGE
    assert perm.state == STATE_ALLOW
    assert perm.is_executable_allow() is False
    assert perm.is_executable_allow(_snap(), _cand(engine_source="MR", entry_mode=""), _policy()) is True


def test_quality_constraint_cannot_mint_and_can_only_shrink():
    held = produce_open_permission(
        _snap(quality_ok=True),
        _cand(engine_source="TREND", entry_mode="TREND"),
        _policy(),
    )
    assert held.state == STATE_HOLD
    denied = produce_open_permission(
        _snap(quality_ok=False, quality_reason="OMEGA"),
        _cand(engine_source="MR"),
        _policy(),
    )
    assert denied.family == FAMILY_MR_EDGE
    assert denied.state == STATE_DENY
    assert denied.is_executable_allow() is False


def test_event_freeze_and_dno():
    dno = produce_open_permission(
        _snap(disable_new_opens=True),
        _cand(),
        _policy(),
    )
    assert dno.state == STATE_DENY
    ro = produce_open_permission(
        _snap(event_mode="REDUCE_ONLY"),
        _cand(),
        _policy(),
    )
    assert ro.state == STATE_HOLD
    panic = produce_open_permission(
        _snap(event_mode="PANIC_EXIT"),
        _cand(),
        _policy(),
    )
    assert panic.state == STATE_DENY


def test_deterministic_same_inputs():
    s = _snap()
    c = _cand()
    p = _policy()
    a = produce_open_permission(s, c, p)
    b = produce_open_permission(s, c, p)
    assert a == b
    assert a.permission_id == b.permission_id


def test_classify_family_identity():
    assert classify_open_family(engine_source="TREND", entry_mode="FAST_PROBE") == FAMILY_FAST_PROBE
    assert classify_open_family(engine_source="MR", entry_mode=ALIGNED_MR_MODE) == FAMILY_ALIGNED_PULLBACK
    assert classify_open_family(engine_source="TREND", entry_mode="") == FAMILY_TREND_CONTINUATION
    assert classify_open_family(engine_source="MR", entry_mode="") == FAMILY_MR_EDGE


def test_shadow_vs_legacy_mr_and_aligned(monkeypatch):
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setenv("V5_P0_ALIGNED_MR", "1")
    mgr = DirectionalGuardManager.get()
    guard = GuardSnapshot(
        market_direction="UP",
        guard_state=GUARD_UP,
        blocked_side="SHORT",
        block_reason="MR_PREMISE_BROKEN(BOUNDARY_WALK_UP)",
        mr_premise="BROKEN",
        mr_lean="UP",
        mr_long_permission="ALLOW",
        mr_short_permission="DENY",
        trend_long_permission="DENY",
        trend_short_permission="DENY",
        grants_trend_entry=True,
    )
    mgr._last = guard
    snap = market_snapshot_from_guard(guard)
    policy = build_policy_context(aligned_mr_enabled=True)

    ok_mr, why_mr = check_open(side="LONG", engine_source="MR", entry_mode="")
    perm_mr = produce_open_permission(
        snap, _cand(engine_source="MR", entry_mode="", side="LONG"), policy
    )
    assert perm_mr.state == STATE_ALLOW
    assert classify_shadow_diff(perm_mr, legacy_ok=ok_mr, legacy_why=why_mr) == DIFF_MATCH

    ok_al, why_al = check_open(side="LONG", engine_source="MR", entry_mode=ALIGNED_MR_MODE)
    perm_al = produce_open_permission(
        snap,
        _cand(engine_source="MR", entry_mode=ALIGNED_MR_MODE, side="LONG"),
        policy,
    )
    assert perm_al.family == FAMILY_ALIGNED_PULLBACK
    assert perm_al.state == STATE_ALLOW
    assert ok_al is True
    assert classify_shadow_diff(perm_al, legacy_ok=ok_al, legacy_why=why_al) == DIFF_EXPECTED_FAMILY_RECLASS

    ok_tr, why_tr = check_open(side="LONG", engine_source="TREND", entry_mode="FAST_PROBE")
    perm_tr = produce_open_permission(
        snap,
        _cand(engine_source="TREND", entry_mode="FAST_PROBE", side="LONG", trend_candidate=True),
        policy,
    )
    assert perm_tr.state == STATE_HOLD
    assert perm_tr.family == FAMILY_FAST_PROBE
    assert ok_tr is False
    assert classify_shadow_diff(perm_tr, legacy_ok=ok_tr, legacy_why=why_tr) == DIFF_EXPECTED_TREND_HOLD


def test_mr_allow_vs_producer_hold_is_unexplained_not_safe_diff():
    from engine.permission.shadow import DIFF_UNEXPLAINED, is_authority_widening

    perm = produce_open_permission(
        _snap(disable_new_opens=True),
        _cand(engine_source="MR", entry_mode=""),
        _policy(),
    )
    assert perm.family == FAMILY_MR_EDGE
    assert perm.state in {STATE_DENY, STATE_HOLD}
    assert classify_shadow_diff(perm, legacy_ok=True, legacy_why="OK") == DIFF_UNEXPLAINED
    assert is_authority_widening(producer_state=perm.state, legacy_state=STATE_ALLOW) is False


def test_legacy_deny_producer_allow_is_authority_widening():
    from engine.permission.shadow import DIFF_UNEXPLAINED, is_authority_widening

    perm = produce_open_permission(
        _snap(),
        _cand(engine_source="MR", entry_mode=""),
        _policy(),
    )
    assert perm.state == STATE_ALLOW
    assert classify_shadow_diff(perm, legacy_ok=False, legacy_why="P0GuardBlock") == DIFF_UNEXPLAINED
    assert is_authority_widening(producer_state=perm.state, legacy_state=STATE_DENY) is True


def test_shadow_write_does_not_grant(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    from engine.permission.shadow import AUTHORITY_CUTOVER, GRANTS_ENTRY_PERMISSION, record_open_permission_shadow

    assert GRANTS_ENTRY_PERMISSION is False
    assert AUTHORITY_CUTOVER is False
    mgr = DirectionalGuardManager.get()
    mgr._last = GuardSnapshot(
        guard_state=GUARD_UP,
        blocked_side="SHORT",
        mr_premise="BROKEN",
        mr_lean="UP",
        mr_long_permission="ALLOW",
        mr_short_permission="DENY",
    )
    row = record_open_permission_shadow(
        symbol="ETHUSDT",
        evt=SimpleNamespace(engine_source="MR", entry_mode=""),
        side="LONG",
        legacy_ok=True,
        legacy_why="OK",
        state_dir=tmp_path,
        event_mode="NORMAL",
        disable_new_opens=False,
    )
    assert row is not None
    assert row["grants_entry_permission"] is False
    assert row["authority_cutover"] is False
    for key in (
        "candidate_id",
        "snapshot_id",
        "producer_revision",
        "legacy_decision",
        "producer_state",
        "family",
        "side",
        "legacy_reason",
        "producer_reasons",
        "quality_constraints",
        "position_constraints",
        "portfolio_constraints",
        "runtime_constraints",
        "classification",
        "timestamp",
    ):
        assert key in row
    assert row["classification"] in {
        DIFF_MATCH,
        DIFF_EXPECTED_FAMILY_RECLASS,
        DIFF_EXPECTED_TREND_HOLD,
        "UNEXPLAINED",
    }
    assert row["classification"] != "ACCEPTABLE_DIFF"
    assert row["classification"] != "PRODUCER_STRICTER"
    assert (tmp_path / "open_permission_shadow.jsonl").is_file()
    assert not str(row["candidate_id"]).endswith("|0")


def test_trend_legacy_allow_is_unexplained_not_expected_hold():
    from engine.permission.shadow import DIFF_UNEXPLAINED

    perm = produce_open_permission(
        _snap(grants_trend_candidate=True),
        _cand(
            engine_source="TREND",
            entry_mode="TREND_CONTINUATION",
            trend_candidate=True,
            trend_strength="STRONG",
        ),
        _policy(),
    )
    assert perm.state == STATE_HOLD
    assert classify_shadow_diff(perm, legacy_ok=True, legacy_why="TREND_ALLOWED") == DIFF_UNEXPLAINED
    assert classify_shadow_diff(perm, legacy_ok=False, legacy_why="P0GuardBlock") == DIFF_EXPECTED_TREND_HOLD


def test_candidate_id_binds_signal_or_bar_not_zero():
    from engine.permission.snapshot import candidate_id_from, open_candidate_from_event

    evt = SimpleNamespace(
        engine_source="MR",
        entry_mode="",
        timestamp="1790003880000",
        bar_index=12,
        signal_id="",
    )
    c = open_candidate_from_event(evt, symbol="ETHUSDT", side="LONG")
    assert c.candidate_id.endswith("|1790003880000:12")
    assert not c.candidate_id.endswith("|0")
    sig = candidate_id_from(
        symbol="ETHUSDT", side="LONG", engine_source="MR", entry_mode="", signal_id="SIG-1"
    )
    assert sig.endswith("|SIG-1")
    missing = candidate_id_from(
        symbol="ETHUSDT", side="LONG", engine_source="MR", entry_mode="", bar_ts_ms=0, bar_index=0
    )
    assert missing.endswith("|UNIDENTIFIED")
    a = open_candidate_from_event(
        SimpleNamespace(engine_source="MR", entry_mode="", timestamp="1790003880000", bar_index=1),
        symbol="ETHUSDT",
        side="LONG",
    )
    b = open_candidate_from_event(
        SimpleNamespace(engine_source="MR", entry_mode="", timestamp="1790003880000", bar_index=2),
        symbol="ETHUSDT",
        side="LONG",
    )
    assert a.candidate_id != b.candidate_id


def test_snapshot_id_includes_all_producer_inputs():
    kwargs = dict(
        guard_state=GUARD_UP,
        mr_premise="BROKEN",
        mr_lean="UP",
        blocked_side="SHORT",
        mr_long_supported=True,
        mr_short_supported=False,
        event_mode="NORMAL",
        disable_new_opens=False,
        grants_trend_candidate=False,
    )
    a = snapshot_id_from_facts(**kwargs, quality_ok=True)
    b = snapshot_id_from_facts(**kwargs, quality_ok=False)
    c = snapshot_id_from_facts(**kwargs, capacity_ok=False)
    d = snapshot_id_from_facts(**kwargs, max_leverage=18.0)
    assert a != b
    assert a != c
    assert a != d


def test_quality_deny_on_full_chain_is_match_not_false_allow(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    from engine.permission.shadow import DIFF_MATCH, record_open_permission_shadow

    mgr = DirectionalGuardManager.get()
    mgr._last = GuardSnapshot(
        guard_state=GUARD_UP,
        blocked_side="SHORT",
        mr_premise="BROKEN",
        mr_lean="UP",
        mr_long_permission="ALLOW",
        mr_short_permission="DENY",
    )
    row = record_open_permission_shadow(
        symbol="ETHUSDT",
        evt=SimpleNamespace(engine_source="MR", entry_mode="", timestamp="1790003880000", bar_index=9),
        side="LONG",
        legacy_ok=False,
        legacy_why="OpenQuality:OMEGA_WEAK",
        state_dir=tmp_path,
        event_mode="NORMAL",
        disable_new_opens=False,
        quality_ok=False,
        quality_reason="OpenQuality:OMEGA_WEAK",
    )
    assert row is not None
    assert row["legacy_decision"] == STATE_DENY
    assert row["producer_state"] == STATE_DENY
    assert row["classification"] == DIFF_MATCH
    assert "QUALITY_CONSTRAINT" in list(row["quality_constraints"] or row["producer_reasons"])

