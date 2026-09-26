"""满仓优胜劣汰：动态评分与轮换决策。"""

from engine.position_rotation import PositionMetrics, decide_rotation, score_new_signal, score_position


def test_early_sl_action(monkeypatch):
    monkeypatch.setenv("V5_ROTATION_EARLY_SL_ROI", "-12")
    m = PositionMetrics("AAAUSDT", "LONG", roi_pct=-15.0, best_roi_pct=2.0, hold_hours=1.0, omega_now=0.2, tier="B")
    s = score_position(m)
    assert s.action == "EARLY_SL"
    assert s.score < 40


def test_early_tp_action(monkeypatch):
    monkeypatch.setenv("V5_ROTATION_EARLY_TP_BEST_ROI", "15")
    monkeypatch.setenv("V5_ROTATION_EARLY_TP_DD", "10")
    m = PositionMetrics(
        "BBBUSDT", "LONG", roi_pct=8.0, best_roi_pct=22.0, hold_hours=2.0, omega_now=0.6, tier="A"
    )
    s = score_position(m)
    assert s.action == "EARLY_TP"


def test_stagnant_action(monkeypatch):
    monkeypatch.setenv("V5_ROTATION_STAGNANT_HOURS", "6")
    monkeypatch.setenv("V5_ROTATION_STAGNANT_ROI", "5")
    m = PositionMetrics(
        "CCCUSDT", "SHORT", roi_pct=1.0, best_roi_pct=3.0, hold_hours=8.0, omega_now=0.4, tier="B"
    )
    s = score_position(m)
    assert s.action == "STAGNANT"


def test_rotate_tagged_weak_for_strong_signal(monkeypatch):
    monkeypatch.setenv("V5_ROTATION_ENABLE", "1")
    monkeypatch.setenv("V5_ROTATION_ALLOW_KEEP", "0")
    monkeypatch.setenv("V5_ROTATION_MIN_NEW_OMEGA", "1.25")
    monkeypatch.setenv("V5_ROTATION_EDGE", "15")
    opens = [
        PositionMetrics("W1USDT", "LONG", roi_pct=-14.0, best_roi_pct=1.0, hold_hours=2.0, omega_now=0.2, tier="B"),
        PositionMetrics("S1USDT", "LONG", roi_pct=18.0, best_roi_pct=20.0, hold_hours=1.0, omega_now=2.0, tier="S"),
    ]
    d = decide_rotation(opens, new_omega=2.5, new_tier="S", new_side="LONG")
    assert d.should_rotate is True
    assert d.victim_symbol == "W1USDT"
    assert d.victim_action == "EARLY_SL"


def test_keep_forbidden_by_default(monkeypatch):
    monkeypatch.setenv("V5_ROTATION_ENABLE", "1")
    monkeypatch.setenv("V5_ROTATION_ALLOW_KEEP", "0")
    monkeypatch.setenv("V5_ROTATION_MIN_NEW_OMEGA", "1.25")
    monkeypatch.setenv("V5_ROTATION_EDGE", "15")
    opens = [
        PositionMetrics("K1USDT", "LONG", roi_pct=3.0, best_roi_pct=5.0, hold_hours=1.0, omega_now=1.0, tier="B"),
    ]
    d = decide_rotation(opens, new_omega=3.0, new_tier="S", new_side="LONG")
    assert d.victim_action == "KEEP"
    assert d.should_rotate is False
    assert "KeepForbidden" in d.reason


def test_weak_forbidden_by_default(monkeypatch):
    monkeypatch.setenv("V5_ROTATION_ENABLE", "1")
    monkeypatch.setenv("V5_ROTATION_ALLOW_KEEP", "0")
    monkeypatch.setenv("V5_ROTATION_ALLOW_WEAK", "0")
    monkeypatch.setenv("V5_ROTATION_MIN_HOLD_MIN", "0")
    monkeypatch.setenv("V5_ROTATION_MIN_NEW_OMEGA", "1.25")
    monkeypatch.setenv("V5_ROTATION_EDGE", "15")
    # score < 35 → WEAK，但未到 EARLY_SL
    opens = [
        PositionMetrics("W2USDT", "LONG", roi_pct=-6.0, best_roi_pct=1.0, hold_hours=2.0, omega_now=0.1, tier="B"),
    ]
    d = decide_rotation(opens, new_omega=3.0, new_tier="S", new_side="LONG")
    assert d.victim_action == "WEAK"
    assert d.should_rotate is False
    assert "WeakForbidden" in d.reason


def test_min_hold_blocks_early_sl(monkeypatch):
    monkeypatch.setenv("V5_ROTATION_ENABLE", "1")
    monkeypatch.setenv("V5_ROTATION_ALLOW_KEEP", "0")
    monkeypatch.setenv("V5_ROTATION_MIN_HOLD_MIN", "90")
    monkeypatch.setenv("V5_ROTATION_CATASTROPHIC_ROI", "-25")
    monkeypatch.setenv("V5_ROTATION_EARLY_SL_ROI", "-12")
    monkeypatch.setenv("V5_ROTATION_MIN_NEW_OMEGA", "1.25")
    opens = [
        PositionMetrics("XMRUSDT", "LONG", roi_pct=-15.0, best_roi_pct=1.0, hold_hours=0.1, omega_now=12.0, tier="S"),
    ]
    d = decide_rotation(opens, new_omega=3.0, new_tier="S", new_side="LONG")
    assert d.should_rotate is False
    assert "MinHold" in d.reason


def test_min_hold_blocks_stagnant_rotate(monkeypatch):
    monkeypatch.setenv("V5_ROTATION_ENABLE", "1")
    monkeypatch.setenv("V5_ROTATION_ALLOW_KEEP", "0")
    monkeypatch.setenv("V5_ROTATION_ALLOW_WEAK", "0")
    monkeypatch.setenv("V5_ROTATION_MIN_HOLD_MIN", "90")
    monkeypatch.setenv("V5_ROTATION_MIN_NEW_OMEGA", "1.25")
    monkeypatch.setenv("V5_ROTATION_STAGNANT_HOURS", "1")
    monkeypatch.setenv("V5_ROTATION_STAGNANT_ROI", "5")
    opens = [
        PositionMetrics("STUSDT", "LONG", roi_pct=1.0, best_roi_pct=2.0, hold_hours=1.2, omega_now=0.3, tier="B"),
    ]
    d = decide_rotation(opens, new_omega=3.0, new_tier="S", new_side="LONG")
    assert d.should_rotate is False
    assert "MinHold" in d.reason or d.victim_action in {"STAGNANT", "WEAK", "KEEP"}


def test_protect_strong_winner(monkeypatch):
    monkeypatch.setenv("V5_ROTATION_ENABLE", "1")
    monkeypatch.setenv("V5_ROTATION_ALLOW_KEEP", "0")
    monkeypatch.setenv("V5_ROTATION_MIN_NEW_OMEGA", "1.25")
    opens = [
        PositionMetrics("WINUSDT", "LONG", roi_pct=20.0, best_roi_pct=22.0, hold_hours=1.0, omega_now=2.2, tier="S"),
    ]
    d = decide_rotation(opens, new_omega=1.5, new_tier="B", new_side="LONG")
    assert d.should_rotate is False
    assert "KeepForbidden" in d.reason or "Protected" in d.reason


def test_new_signal_score_scales_with_omega():
    weak = score_new_signal(omega=0.5, tier="B")
    strong = score_new_signal(omega=3.5, tier="S")
    assert strong > weak
