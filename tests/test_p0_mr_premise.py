"""P0 MR premise: OFF is not true-range. Gate is unvalidated veto, not a grant."""
from __future__ import annotations

from engine.orthogonal.directional_guard import (
    GUARD_DOWN,
    GUARD_OFF,
    GUARD_UP,
    DirectionalGuardManager,
    GuardEvidence,
    check_open,
    first_screen_payload,
    off_edge_threshold,
)
from engine.orthogonal.mr_premise import (
    PERM_ALLOW,
    PERM_DENY,
    STATUS_BROKEN,
    STATUS_UNPROVEN,
    STATUS_VALID,
    STATUS_WEAK,
    PremiseSnapshot,
    _lean_from,
    classify_mr_premise,
    mr_permissions,
)


def _mixed(**kw) -> GuardEvidence:
    base = dict(
        n_valid=24, n_up=12, n_down=12, n_neutral=0,
        median_ret=0.0, fresh=True,
        btc_ret_4h=0.001, btc_ret_24h=0.002,
        btc_last=77000.0, chop_4h=False,
        h1_major="NONE", h1_small="NONE",
    )
    base.update(kw)
    return GuardEvidence(**base)


def _chop_red(**kw) -> GuardEvidence:
    base = dict(
        n_valid=24, n_up=0, n_down=24, n_neutral=0,
        median_ret=-0.03, fresh=True,
        btc_ret_4h=-0.02, btc_ret_24h=-0.03,
        btc_last=75600.0, chop_4h=True,
        h1_major="NONE", h1_small="NONE",
    )
    base.update(kw)
    return GuardEvidence(**base)


def _chop_green_weak(**kw) -> GuardEvidence:
    """24/24 up + chop, 4h move too small to BROKEN. Matches the ORDI hole."""
    base = dict(
        n_valid=24, n_up=24, n_down=0, n_neutral=0,
        median_ret=0.03, fresh=True,
        btc_ret_4h=0.002, btc_ret_24h=0.03,
        btc_last=77000.0, chop_4h=True,
        h1_major="NONE", h1_small="NONE",
    )
    base.update(kw)
    return GuardEvidence(**base)


def _walk_up_ohlcv(n: int = 160) -> list[tuple[int, float, float, float, float, float]]:
    rows = []
    for i in range(n):
        ts = i * 180_000
        if i < 80:
            rows.append((ts, 100.0, 101.0, 99.0, 100.0, 1.0))
        else:
            rows.append((ts, 101.5, 102.2, 100.2, 102.0, 1.0))
    return rows


def test_classify_does_not_import_closed_mp_shadow():
    import ast
    from pathlib import Path
    src = Path("engine/orthogonal/mr_premise.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.append(str(node.module or ""))
    assert not any("mr_premise_shadow" in x for x in imported)
    prem = classify_mr_premise(
        fresh=True, n_valid=24, n_up=12, n_down=12, median_ret=0.0,
    )
    assert prem.grants_trend_entry is False
    assert prem.status == STATUS_UNPROVEN


def test_no_chop_mixed_book_is_unproven_not_valid(monkeypatch):
    monkeypatch.setenv("V5_P0_OFF_EDGE_MULT", "2")
    monkeypatch.setenv("V5_P0_OFF_EDGE_ENABLE", "1")
    DirectionalGuardManager.reset()
    mgr = DirectionalGuardManager.get()
    snap = None
    for _ in range(3):
        snap = mgr.note_window(_mixed())
    assert snap.guard_state == GUARD_OFF
    assert snap.mr_premise == STATUS_UNPROVEN
    assert snap.blocked_side == "NONE"
    assert snap.mr_long_permission == "ALLOW"
    assert snap.grants_trend_entry is False
    assert off_edge_threshold(0.005) == 0.005
    DirectionalGuardManager.reset()


def test_chop_and_mixed_book_is_positive_valid(monkeypatch):
    monkeypatch.setenv("V5_P0_OFF_EDGE_ENABLE", "0")
    DirectionalGuardManager.reset()
    snap = None
    mgr = DirectionalGuardManager.get()
    for _ in range(3):
        snap = mgr.note_window(_mixed(chop_4h=True))
    assert snap.mr_premise == STATUS_VALID
    assert snap.blocked_side == "NONE"
    assert off_edge_threshold(0.005) == 0.005
    DirectionalGuardManager.reset()


def test_24h_down_book_beats_h1_small_up_bounce():
    prem = classify_mr_premise(
        fresh=True, n_valid=24, n_up=3, n_down=21,
        median_ret=-0.023, chop_4h=True,
        h1_major="NONE", h1_small="UP",
        btc_ret_24h=-0.009, btc_ret_4h=0.002,
    )
    assert "PROPAGATION_24H_DOWN" in prem.witnesses
    assert prem.lean == "DOWN"
    ml, ms, _, _ = mr_permissions(guard_state="OFF", premise=prem)
    assert ml == PERM_DENY
    assert ms == PERM_ALLOW
    DirectionalGuardManager.reset()
    ev = GuardEvidence(
        n_valid=24, n_up=3, n_down=21, n_neutral=0,
        median_ret=-0.023, fresh=True,
        btc_ret_4h=0.0027, btc_ret_24h=-0.009,
        btc_last=80615.0,
        chop_4h=True, h1_major="NONE", h1_small="UP",
    )
    mgr = DirectionalGuardManager.get()
    snap = None
    for _ in range(3):
        snap = mgr.note_window(ev)
    assert snap.guard_state != GUARD_UP
    assert snap.blocked_side == "LONG"
    assert snap.mr_short_permission == "ALLOW"
    DirectionalGuardManager.reset()
    prem = classify_mr_premise(
        fresh=True, n_valid=24, n_up=2, n_down=22,
        median_ret=-0.03, chop_4h=True,
        btc_ret_24h=-0.03, btc_ret_4h=-0.002,
    )
    assert prem.status == STATUS_WEAK
    assert prem.witnesses == ("PROPAGATION_24H_DOWN",)
    assert prem.lean == "DOWN"
    assert "BINANCE_TICKER_24H" in prem.windows
    assert prem.close_policy == "NONE"
    ml, ms, _, _ = mr_permissions(guard_state="OFF", premise=prem)
    assert ml == PERM_DENY
    assert ms == PERM_ALLOW


def test_24h_plus_4h_is_broken_hemostasis(monkeypatch):
    monkeypatch.setenv("V5_P0_OFF_EDGE_MULT", "2")
    prem = classify_mr_premise(
        fresh=True, n_valid=24, n_up=0, n_down=24,
        median_ret=-0.03, chop_4h=True,
        btc_ret_24h=-0.03, btc_ret_4h=-0.02,
    )
    assert prem.status == STATUS_BROKEN
    assert prem.close_policy == "CONSERVATIVE_HEMOSTASIS"
    assert prem.judgment_verified is False
    DirectionalGuardManager.reset()
    mgr = DirectionalGuardManager.get()
    snap = None
    for _ in range(3):
        snap = mgr.note_window(_chop_red())
    assert snap.guard_state == GUARD_OFF
    assert snap.mr_premise == STATUS_BROKEN
    assert snap.mr_lean == "DOWN"
    assert snap.blocked_side == "LONG"
    assert snap.mr_long_permission == PERM_DENY
    assert snap.mr_short_permission == PERM_ALLOW
    assert snap.mr_close_policy == "CONSERVATIVE_HEMOSTASIS"
    ok, reason = check_open(side="LONG", engine_source="MR")
    assert ok is True
    assert "P0_COUNTER_TREND" in reason
    ok, _ = check_open(side="SHORT", engine_source="MR")
    assert ok is True
    assert off_edge_threshold(0.005) == 0.005
    screen = first_screen_payload(snap)
    assert "保守止血" in screen["动作"]
    assert "仅1份额" in screen["动作"]
    assert snap.grants_trend_entry is False
    DirectionalGuardManager.reset()


def test_walking_4h_rails_break_premise_without_hourly():
    prem = classify_mr_premise(
        fresh=True, n_valid=24, n_up=11, n_down=13,
        median_ret=-0.001, chop_4h=False,
        btc_ret_24h=0.002, btc_ret_4h=0.001,
        ohlcv_3m=_walk_up_ohlcv(),
    )
    assert prem.status == STATUS_BROKEN
    assert any(w.startswith("BOUNDARY_WALK") for w in prem.witnesses)
    assert any(w.startswith("ALONG_RAIL") for w in prem.witnesses)
    assert prem.grants_trend_entry is False


def test_single_m15_grind_is_weak_not_broken():
    rows = []
    px = 100.0
    for i in range(20):
        px *= 0.997
        rows.append((i * 180_000, px, px + 0.1, px - 0.2, px, 1.0))
    prem = classify_mr_premise(
        fresh=True, n_valid=24, n_up=12, n_down=12,
        median_ret=0.0, chop_4h=False,
        btc_ret_24h=0.0, btc_ret_4h=0.0,
        ohlcv_3m=rows,
    )
    assert prem.status == STATUS_WEAK
    assert prem.witnesses[0].startswith("M15_GRIND")


def test_weak_24h_up_blocks_mr_short_allows_mr_long(monkeypatch):
    monkeypatch.setenv("V5_P0_OFF_EDGE_ENABLE", "0")
    DirectionalGuardManager.reset()
    mgr = DirectionalGuardManager.get()
    snap = None
    for _ in range(3):
        snap = mgr.note_window(_chop_green_weak())
    assert snap.guard_state == GUARD_OFF
    assert snap.mr_premise == STATUS_WEAK
    assert snap.mr_lean == "UP"
    assert snap.blocked_side == "SHORT"
    assert snap.mr_long_permission == "ALLOW"
    assert snap.mr_short_permission == "DENY"
    ok_s, reason = check_open(side="SHORT", engine_source="MR")
    assert ok_s is True
    assert "P0_COUNTER_TREND" in reason
    ok_l, _ = check_open(side="LONG", engine_source="MR")
    assert ok_l is True
    screen = first_screen_payload(snap)
    assert "仅1份额" in screen["动作"]
    DirectionalGuardManager.reset()


def test_24h_down_not_cancelled_by_failed_reclaim_up():
    assert _lean_from(["PROPAGATION_24H_DOWN", "FAILED_RECLAIM_UP"]) == "DOWN"
    prem = PremiseSnapshot(
        status=STATUS_BROKEN,
        witnesses=("PROPAGATION_24H_DOWN", "FAILED_RECLAIM_UP"),
        lean="DOWN",
        close_policy="CONSERVATIVE_HEMOSTASIS",
    )
    ml, ms, _, _ = mr_permissions(guard_state="OFF", premise=prem)
    assert ml == PERM_DENY
    assert ms == PERM_ALLOW


def test_broken_down_lean_allows_mr_short_not_trend(monkeypatch):
    monkeypatch.setenv("V5_P0_OFF_EDGE_ENABLE", "0")
    prem = classify_mr_premise(
        fresh=True, n_valid=24, n_up=0, n_down=24,
        median_ret=-0.03, chop_4h=True,
        btc_ret_24h=-0.03, btc_ret_4h=-0.02,
    )
    ml, ms, tl, ts = mr_permissions(guard_state="OFF", premise=prem)
    assert prem.status == STATUS_BROKEN
    assert prem.lean == "DOWN"
    assert ml == PERM_DENY
    assert ms == PERM_ALLOW
    assert tl == PERM_DENY
    assert ts == PERM_DENY
    DirectionalGuardManager.reset()
    mgr = DirectionalGuardManager.get()
    snap = None
    for _ in range(3):
        snap = mgr.note_window(_chop_red())
    ok_s, _ = check_open(side="SHORT", engine_source="MR")
    ok_l, _ = check_open(side="LONG", engine_source="MR")
    assert snap.blocked_side == "LONG"
    assert ok_s is True
    assert ok_l is True
    DirectionalGuardManager.reset()


def test_directional_down_still_blocks_long_when_unproven():
    DirectionalGuardManager.reset()
    ev = GuardEvidence(
        n_valid=24, n_up=0, n_down=24, n_neutral=0,
        median_ret=-0.03, fresh=True,
        btc_ret_4h=-0.02, btc_ret_24h=-0.027,
        btc_last=75700.0, btc_low_24h=75600.0,
        chop_4h=False, h1_major="DOWN", h1_small="DOWN",
    )
    mgr = DirectionalGuardManager.get()
    snap = None
    for _ in range(2):
        snap = mgr.note_window(ev)
    assert snap.guard_state == GUARD_DOWN
    assert snap.mr_premise == STATUS_UNPROVEN
    assert snap.blocked_side == "LONG"
    assert snap.mr_short_permission == "ALLOW"
    assert snap.grants_trend_entry is False
    DirectionalGuardManager.reset()


def test_stale_is_unknown_fail_closed():
    DirectionalGuardManager.reset()
    snap = DirectionalGuardManager.get().note_window(
        GuardEvidence(n_valid=0, fresh=False),
    )
    assert snap.guard_state != GUARD_OFF or snap.mr_premise == "UNKNOWN"
    assert snap.blocked_side == "BOTH"
    assert snap.grants_trend_entry is False
    DirectionalGuardManager.reset()


def test_ledger_records_and_resolves(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("V5_P0_MR_PREMISE_LEDGER", "1")
    from engine.orthogonal import mr_premise_ledger as led
    led.reset_for_tests()
    DirectionalGuardManager.reset()
    mgr = DirectionalGuardManager.get()
    for _ in range(2):
        mgr.note_window(_chop_red())
    led.record_attempt(
        symbol="ETHUSDT", side="LONG", blocked=True, reason="MR_PREMISE_BROKEN",
        entry=100.0, h4=102.0, l4=98.0, bar_ts_ms=1_000_000, engine_source="MR",
    )
    led.resolve_on_bar("ETHUSDT", 1_000_000 + 80 * 180_000, 97.0, 100.0, 96.5)
    text = (tmp_path / "mr_premise_ledger.jsonl").read_text(encoding="utf-8")
    assert "MR_CANDIDATE" in text
    assert "MR_COUNTERFACTUAL" in text
    assert "CONTINUED" in text
    led.reset_for_tests()
    DirectionalGuardManager.reset()
