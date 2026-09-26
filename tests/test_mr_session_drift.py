"""Legacy name: P0 directional guard replaced the CN-session 70% count gate."""
from __future__ import annotations

from engine.live import open_quality as oq
from engine.orthogonal.directional_guard import DirectionalGuardManager


def test_drift_gate_is_p0_fail_closed_until_ticked():
    DirectionalGuardManager.reset()
    ok, reason = oq.check_mr_session_drift_gate(side="LONG", engine_source="MR")
    assert ok is False
    assert "P0GuardStale" in reason
    DirectionalGuardManager.reset()
