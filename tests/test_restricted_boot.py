from __future__ import annotations

import pytest

from engine.live.restricted_boot import (
    CONTRACT,
    apply_restricted_boot_contract,
    enforce_restricted_boot,
    restricted_boot_enabled,
    validate_restricted_boot_contract,
)


def test_restricted_boot_off_by_default(monkeypatch):
    monkeypatch.delenv("RESTRICTED_BOOT", raising=False)
    assert restricted_boot_enabled() is False
    assert validate_restricted_boot_contract() == []
    assert enforce_restricted_boot() == []


def test_restricted_boot_valid_contract(monkeypatch):
    monkeypatch.setenv("RESTRICTED_BOOT", "1")
    for k, v in CONTRACT:
        monkeypatch.setenv(k, v)
    assert enforce_restricted_boot() == []
    for k, v in CONTRACT:
        assert __import__("os").environ.get(k) == v


def test_restricted_boot_mismatch_forces_disable_new_opens(monkeypatch, tmp_path):
    monkeypatch.setenv("RESTRICTED_BOOT", "1")
    monkeypatch.setenv("DISABLE_NEW_OPENS", "0")
    monkeypatch.setenv("V5_FAST_TREND_SEARCH_SHADOW", "1")
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "0")
    issues = enforce_restricted_boot(state_dir=tmp_path)
    assert issues
    assert __import__("os").environ.get("DISABLE_NEW_OPENS") == "1"


def test_restricted_boot_mismatch_exit(monkeypatch):
    monkeypatch.setenv("RESTRICTED_BOOT", "1")
    monkeypatch.setenv("V5_RESTRICTED_BOOT_ON_MISMATCH", "exit")
    monkeypatch.delenv("DISABLE_NEW_OPENS", raising=False)
    with pytest.raises(RuntimeError, match="RESTRICTED_BOOT"):
        enforce_restricted_boot()
