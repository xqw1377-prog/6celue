"""Isolation gates: path escape, import graph, idle import, protected hashes."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from strategy_research.iqta_maps.isolation import (
    PROTECTED_MAIN_CHAIN_REL,
    assert_research_write_path,
    repo_root,
    research_state_root,
    write_research_json,
)
from strategy_research.iqta_maps.isolation_audit import (
    assert_import_idle,
    protected_file_hashes,
    scan_live_must_not_import_research,
    scan_research_must_not_import_execution,
)

# Round-start hashes of files Module 05 is forbidden to touch.
# portfolio_regime.py is intentionally NOT in this list (judgment-bias exception).
# Parent 4a118d7 already failed this pin. The RS-fill pin (86a51be) still matches
# exec_submit.py, capital_opportunity.py, dashboard/app.py, and main_v5.py, so
# those four stay. The other five were re-read and then bound to the reviewed tree:
# orchestrator.py: public-kline 418/429 cooldown, and startup leverage/orphan
# setup reuses the startup position book or skips setup when that book is unknown.
# start_live14.ps1: the two V5_RS_SELECTION_BATCH_SEC assignments are 6, already
# on 4a118d7; this pin does not edit the script.
# order_worker.py: parent added the default-off impulse-switch pause check;
# 3ffe3c2 passes the open discount through the worker snapshot.
# agent.py and trader.py: one discount at the final cap, then candidate-field
# isolation and lifecycle-bound hold-trail notes.
# 91414c0 follow-up: agent.py no longer treats a flat book as this close's fill;
# order_worker.py does not send an intent that was already submitted.
# 2aa9874 follow-up: a close is verified only when this request's receipt has a
# positive finite price and covers the held quantity. Exit audit keys are the
# lifecycle and the exit request. trader.py passes that lifecycle into the audit.
# cc5f658 follow-up: the close event keeps entry, risk, and quantity after the
# trader clears the position. An overfill is not a verified close, and voiding
# one exit request leaves the other requests on that lifecycle.
# 275fba2 follow-up: a reduced position's contribution is price movement times
# the filled fraction of the initial quantity. Each exit intent has its own
# request id, and a later position cannot replace that id.
# 935883f follow-up: one exchange fill is booked once across exit requests.
# The same attribution is what continuity and learning read.
# 24770bf follow-up: a regular close reports the exchange order into that ledger.
# A cumulative average prices only the new quantity, and a damaged ledger
# does not publish a verified return.
# 1dfb0ac follow-up: a partial fill is booked while the remainder stays open.
# A reduce receipt must carry the exchange client order id.
FROZEN_PROTECTED = {
    "engine/live/agent.py": "dda0ce8a5ee3b011103c6bb8e654a59df074d3ea6d10f8b358157c882ed62dfe",
    "engine/live/orchestrator.py": "1b05ecaeb5a51469e4deb2d3e2ee97d0cebca7793e6119e4bc5d47065e525b88",
    "engine/live/order_worker.py": "cda699f67a99d1a6f68ea88042a1009c193dbb5895c1e795040f3cac4bad550c",
    "engine/live/exec_submit.py": "f838cad25c9ae4843fbf13ac93bdcf806b89799a097bec97328fe29fe79fe3d5",
    "engine/trader.py": "3d93f641f4c513a52e960472405202e4a9877f67292fd72e89598d1bf3c4e998",
    "engine/capital_opportunity.py": "debf23bdb9ad1a4ab9d164f236162f564522c55f17a175627667fb01feec8f81",
    "scripts/start_live14.ps1": "1417bd2fa9adf80892f2da238048fffd08d0c4b31bf9b5d5cb07fe15e6dfaea0",
    "dashboard/app.py": "bcff3fdd59a3f2c39a8a1840af0394ec9aa5a9b28da7bff2c9fdfa357f3494e5",
    "main_v5.py": "99f6ba0f7c29e27b91476a32e5ab759aa06c9226b9114956f8e3b19107aa2c4d",
}


def test_blocks_write_under_state_live():
    with pytest.raises(PermissionError):
        assert_research_write_path(repo_root() / "state_live" / "probe.json")


def test_allows_research_state_write():
    path = research_state_root() / "ok.json"
    assert assert_research_write_path(path) == path.resolve()


def test_blocks_dotdot_escape_to_state_live():
    sneaky = research_state_root() / ".." / ".." / "state_live" / "x.json"
    with pytest.raises(PermissionError):
        assert_research_write_path(sneaky)


def test_blocks_absolute_path_outside_research(tmp_path):
    with pytest.raises(PermissionError):
        assert_research_write_path(tmp_path / "outside.json")


def test_symlink_escape_blocked(tmp_path):
    target = tmp_path / "outside.json"
    target.write_text("x", encoding="utf-8")
    link_dir = research_state_root() / "_symlink_probe"
    link_dir.mkdir(parents=True, exist_ok=True)
    link = link_dir / "escape.json"
    try:
        if link.exists() or link.is_symlink():
            link.unlink()
        os.symlink(target, link)
    except OSError:
        pytest.skip("symlink not permitted")
    try:
        with pytest.raises(PermissionError):
            assert_research_write_path(link)
    finally:
        try:
            link.unlink()
        except OSError:
            pass


def test_live_must_not_import_research():
    assert scan_live_must_not_import_research() == []


def test_research_must_not_import_execution():
    assert scan_research_must_not_import_execution() == []


def test_import_idle_no_threads_or_sockets():
    out = assert_import_idle()
    assert out["socket_blocked"] is True


def test_protected_main_chain_hashes_unchanged():
    current = protected_file_hashes()
    for rel in PROTECTED_MAIN_CHAIN_REL:
        assert current[rel]["exists"] is True
        expected = FROZEN_PROTECTED.get(rel)
        if expected:
            assert current[rel]["sha256"] == expected, rel


def test_write_research_json_only_under_research_state():
    payload = {"research_only": True, "ok": True}
    path = write_research_json("r0/_probe.json", payload)
    assert path.is_file()
    assert json.loads(path.read_text(encoding="utf-8"))["ok"] is True
    path.unlink()
