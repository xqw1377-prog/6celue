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
FROZEN_PROTECTED = {
    # 2026-10-16 risk handover + protection SM (pre-review, not acceptance;
    # chain: c6979783b37d…3fb93 -> 97da12423ce9…8ab46 -> 112a92b77d3e…279ab
    # -> 289e652e6261…ade0fde (ambiguous-first submit, place-before-retire cleanup)
    # -> db2296714dff…be367c (every close/reduce via guarded_close, reduce keeps stops until remainder ACK)
    # -> b9dde7df2a63…a60e46 (undefined names fixed; commit a2ece2b)
    # -> 5df6e137cffe…35941e295 (trail never loosens the resting stop; commit 55b7ff0)
    # -> dd842526608f…35db95 (kill-line headroom no longer sizes opens; commit 26c9844)
    # -> this: MR may fill RS-empty slots at reduced risk (V5_RS_FILL_RISK_MULT, default 0.5).
    # agent.py: bound pre-open algo-book refresh below the outer bar timeout.
    "engine/live/agent.py": "80117121d63b9daebb3f7aaa1b0261b8ae449a5d363b1c10f64bb32b9f7fc180",
    "engine/live/orchestrator.py": "731a76bbd49406863dcbbbee9b428a47257d4c6ac2a008b918cffd8a4951017c",
    # order_worker.py: 90e149991525…296a16 -> this: worker close via guarded_close (pre-review).
    "engine/live/order_worker.py": "5a2793e252c0548de313ddb8200751a2e97054ca3dbcb91efecdd59423b3c451",
    "engine/live/exec_submit.py": "f838cad25c9ae4843fbf13ac93bdcf806b89799a097bec97328fe29fe79fe3d5",
    # trader.py: due-bar open failure is rejected and voided on that bar.
    "engine/trader.py": "a0363161d8dfb8389fd77b92dff67e4dde6b477aeca39672240542a5bab061f1",
    "engine/capital_opportunity.py": "debf23bdb9ad1a4ab9d164f236162f564522c55f17a175627667fb01feec8f81",
    # 2026-10-16 risk 2%/1%, leverage 18, handover keys (pre-review, not acceptance;
    # chain: 46c84783c8a7…6987d -> 90ce3fa4b56f…80c8f -> 8093a3b8be25…b69a6 -> ae5b619adef7…bdb66f
    # -> this: 2026-10-20 operator pause of TREND/FAST_PROBE new opens).
    "scripts/start_live14.ps1": "939ed20a46f92c4b791555c5fdbace7055914d97a8b3a936d64ecdb56ae47278",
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
