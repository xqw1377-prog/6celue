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
    "engine/live/agent.py": "14dbed61fd6a6a38edd7dda51df3f61c66506ae7ea170b7ce01e7cf0393da935",
    "engine/live/orchestrator.py": "9a0585d365731fbf8587c2fa64f396aa206a68ffc3a977fcd2449a1daa93e8fa",
    "engine/live/order_worker.py": "20c6194554f8c6e727cdc5b18cf5a8c43809e2dec9532c2bd172406210db7c0c",
    "engine/live/exec_submit.py": "013cd37c1e236ac395ddc8bd52bb3ad145bff9841421263458f86cc28c7313ae",
    "engine/trader.py": "5a47a98cd2968d6bb4d80007a358218baedc93e54ffbdc372da06806c04aeb2a",
    "engine/capital_opportunity.py": "363a623fb1c9681e0a0f552113971878ed2e6cb8421430d11b4fd0c2cc1f97a5",
    "scripts/start_live14.ps1": "64a5ff65fd0e3423cf7ec8c6ef017a3384e4a7b1803a5698ddc582973debe2dd",
    "dashboard/app.py": "f29ce9ba40c64053add6368f8a268e790c3dc7a4c27aecdd26b8f721e2789afe",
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
