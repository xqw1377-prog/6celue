"""Four offline contracts, one candidate, one submit time.

The narrow pause stays off in every group. Step 1 is “an explicit ban beats
the fade.” Step 2 is “a stall does not add a reverse permission.” The shipped
code is both. The other three are the same functions with one of those two
branches put back, so a hit is not counted twice.

Passing the ENA-shaped sequence does not invent the missing permission text
for that historical fill.
"""
from __future__ import annotations

import hashlib
from dataclasses import replace

import pytest

from engine.live.impulse_switch_pause import pause_enabled
from engine.orthogonal.directional_guard import (
    GUARD_DOWN,
    GUARD_OFF,
    GUARD_STALE,
    P0_VERSION,
    DirectionalGuardManager,
    GuardSnapshot,
    _directional_state_bans,
    _engine_opens_side,
    check_open,
)

SUBMIT_TS = "2026-11-19T12:06:00+08:00"
CANDIDATE = "ENAUSDT|LONG|MR_EDGE"
STALL = "IMPULSE_4H_REVERSAL(stalled=DOWN,24h=-0.0200,4h=0.0010)"

# grants: the stall writes a reverse ALLOW and the engine early-return honors it.
# ban: an explicit DIRECTIONAL state beats the counter-trend exemption.
VERSIONS = (
    ("baseline", True, False),
    ("step1", True, True),
    ("step2", False, False),
    ("both", False, True),
)


def _book_id(snap: GuardSnapshot) -> str:
    blob = "|".join(
        [
            str(snap.p0_version or P0_VERSION),
            snap.guard_state,
            snap.blocked_side,
            snap.block_reason,
            snap.mr_long_permission,
            snap.mr_short_permission,
            snap.mr_lean,
        ]
    )
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


def _source(why: str) -> str:
    if why.startswith("OK:ENGINE_OWNS_SIDE"):
        return "OK:ENGINE_OWNS_SIDE"
    if why.startswith("OK:P0_COUNTER_TREND"):
        return "OK:P0_COUNTER_TREND"
    if why.startswith("OK:OPEN_FOLLOWS_TURN"):
        return "OK:OPEN_FOLLOWS_TURN"
    if "EXPLICIT_DIRECTIONAL_BAN" in why:
        return "EXPLICIT_DIRECTIONAL_BAN"
    if why.startswith("P0GuardStale"):
        return "P0GuardStale"
    if why == "OK":
        return "INHERITED_PERMISSION"
    if why.startswith("P0GuardBlock"):
        return "P0GuardBlock"
    return why


def _stall(prior: GuardSnapshot, *, grants: bool) -> GuardSnapshot:
    """Fold one stall onto the prior book. grants=True is the pre-step-2 contract."""
    if grants:
        return replace(
            prior,
            guard_state=GUARD_OFF,
            market_direction="NONE",
            blocked_side="SHORT",
            block_reason=STALL,
            mr_long_permission="ALLOW",
            mr_short_permission="DENY",
            trend_long_permission="DENY",
            trend_short_permission="DENY",
        )
    mr_l = str(prior.mr_long_permission or "").upper()
    return replace(
        prior,
        market_direction="NONE",
        blocked_side="SHORT" if mr_l == "ALLOW" else "BOTH",
        block_reason=STALL,
        mr_short_permission="DENY",
        trend_long_permission="DENY",
        trend_short_permission="DENY",
    )


def _engine_with_old_stall_grant(snap, side):
    why = str(getattr(snap, "block_reason", "") or "")
    sd = str(side or "").upper()
    if why.startswith("IMPULSE_4H_REVERSAL"):
        if "stalled=DOWN" in why and sd == "LONG":
            return True
        if "stalled=UP" in why and sd == "SHORT":
            return True
    return _engine_opens_side(snap, side)


def _run(monkeypatch, snap: GuardSnapshot, *, grants: bool, ban: bool) -> dict:
    assert pause_enabled() is False
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard._engine_opens_side",
        _engine_with_old_stall_grant if grants else _engine_opens_side,
    )
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard._directional_state_bans",
        _directional_state_bans if ban else (lambda _snap, _side: False),
    )
    DirectionalGuardManager.get()._last = snap
    ok, why = check_open(side="LONG", engine_source="MR", entry_mode="MR_EDGE")
    return {
        "allowed": ok,
        "permission_source": _source(why),
        "snapshot_version": _book_id(snap),
        "p0_version": snap.p0_version,
        "guard_state": snap.guard_state,
        "submit_ts": SUBMIT_TS,
        "candidate": CANDIDATE,
        "pause": False,
        "reason": why,
    }


@pytest.fixture
def quiet_book(monkeypatch):
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setenv("V5_P0_IMPULSE_SWITCH_PAUSE", "0")
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard.live_open_bias_side",
        lambda: "",
    )
    DirectionalGuardManager.reset()
    yield
    DirectionalGuardManager.reset()


def test_pause_stays_off_and_the_shipped_branches_are_the_both_column(quiet_book):
    assert pause_enabled() is False
    assert _directional_state_bans(
        GuardSnapshot(guard_state=GUARD_DOWN), "LONG"
    ) is True
    assert _engine_opens_side(
        GuardSnapshot(block_reason=STALL), "LONG"
    ) is False


def test_ban_then_stall_without_a_new_permit_needs_both_steps(quiet_book, monkeypatch):
    """Previous book already bans longs. The stall adds no independent long permit.

    Neither step alone stops the long: step 1 still sees the stall grant, and
    step 2 still lets the fade through the ban. Only both refuse it. That hit
    is the combination, not two hits to add.
    """
    prior = GuardSnapshot(
        market_direction="DOWN",
        guard_state=GUARD_DOWN,
        blocked_side="LONG",
        block_reason="DIRECTIONAL_DOWN_BLOCK_MR_LONG",
        mr_premise="WEAK",
        mr_lean="DOWN",
        mr_long_permission="DENY",
        mr_short_permission="ALLOW",
        p0_version=P0_VERSION,
    )
    prior_id = _book_id(prior)
    rows = []
    for name, grants, ban in VERSIONS:
        row = _run(monkeypatch, _stall(prior, grants=grants), grants=grants, ban=ban)
        row["version"] = name
        row["input_version"] = prior_id
        rows.append(row)
    by = {r["version"]: r for r in rows}
    assert len({r["submit_ts"] for r in rows}) == 1
    assert len({r["candidate"] for r in rows}) == 1
    assert len({r["input_version"] for r in rows}) == 1
    assert all(r["pause"] is False for r in rows)
    assert by["baseline"]["allowed"] is True
    assert by["baseline"]["permission_source"] == "OK:ENGINE_OWNS_SIDE"
    assert by["step1"]["allowed"] is True
    assert by["step1"]["permission_source"] == "OK:ENGINE_OWNS_SIDE"
    assert by["step2"]["allowed"] is True
    assert by["step2"]["permission_source"] == "OK:P0_COUNTER_TREND"
    assert by["both"]["allowed"] is False
    assert by["both"]["permission_source"] == "EXPLICIT_DIRECTIONAL_BAN"
    assert by["both"]["guard_state"] == GUARD_DOWN


def test_a_fresh_independent_permit_is_not_blocked_by_the_stall(quiet_book, monkeypatch):
    prior = GuardSnapshot(
        market_direction="NONE",
        guard_state=GUARD_OFF,
        blocked_side="SHORT",
        block_reason="MR_PREMISE_VALID(INDEPENDENT)",
        mr_premise="VALID",
        mr_lean="NONE",
        mr_long_permission="ALLOW",
        mr_short_permission="DENY",
        p0_version=P0_VERSION,
    )
    for name, grants, ban in VERSIONS:
        row = _run(monkeypatch, _stall(prior, grants=grants), grants=grants, ban=ban)
        assert row["allowed"] is True, (name, row["reason"])
        assert row["pause"] is False
        if name in {"step2", "both"}:
            assert row["permission_source"] == "INHERITED_PERMISSION", row
            assert row["guard_state"] == GUARD_OFF


def test_revoked_expired_or_unconfirmed_allow_is_not_reused(quiet_book, monkeypatch):
    """Submit reads the book at submit time. An earlier ALLOW is not a permit."""
    old_allow = GuardSnapshot(
        guard_state=GUARD_OFF,
        blocked_side="SHORT",
        block_reason="MR_PREMISE_VALID(INDEPENDENT)",
        mr_lean="NONE",
        mr_long_permission="ALLOW",
        mr_short_permission="DENY",
        p0_version=P0_VERSION,
    )
    revoked = GuardSnapshot(
        guard_state=GUARD_OFF,
        blocked_side="BOTH",
        block_reason="MR_PREMISE_BROKEN(REVOKED)",
        mr_lean="NONE",
        mr_long_permission="DENY",
        mr_short_permission="DENY",
        p0_version=P0_VERSION,
    )
    for name, grants, ban in VERSIONS:
        row = _run(monkeypatch, revoked, grants=grants, ban=ban)
        assert row["allowed"] is False, name
        assert row["permission_source"] == "P0GuardBlock"
        assert row["snapshot_version"] != _book_id(old_allow)
        assert "INDEPENDENT" not in row["reason"]

    DirectionalGuardManager.reset()
    for name, grants, ban in VERSIONS:
        row = _run(
            monkeypatch,
            DirectionalGuardManager.get().snapshot(),
            grants=grants,
            ban=ban,
        )
        assert row["allowed"] is False, name
        assert row["permission_source"] == "P0GuardStale"
        assert row["guard_state"] == GUARD_STALE
        assert row["snapshot_version"] != _book_id(old_allow)
