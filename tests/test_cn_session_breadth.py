from types import SimpleNamespace

import pytest

from engine.breadth_manager import BreadthManager
from engine.cn_session_breadth import (
    classify_cn_session_breadth,
    cn_session_ref_open,
    open_alignment,
    reverse_omega_mult,
    session_change_pct,
    vote_dir,
)
from engine.live import open_quality as oq


def _bar(ts_ms: int, open_px: float):
    return SimpleNamespace(timestamp_ms=ts_ms, open=open_px, timestamp=str(ts_ms))


def _reset_bm():
    BreadthManager._instance = None


@pytest.fixture(autouse=True)
def _isolate_breadth_manager(monkeypatch):
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "0")
    _reset_bm()
    yield
    _reset_bm()


def _fill_universe(*, btc: float, same: int, other: float, n: int = 24) -> dict[str, float]:
    coins = [
        "HYPE", "ENA", "NEAR", "TAO", "LINK", "AAVE", "DOGE", "ADA",
        "XMR", "SUI", "FET", "ORDI", "SOL", "ETH", "XRP", "LTC",
        "AVAX", "WLD", "BNB", "OP", "TIA", "RENDER", "BCH",
    ]
    out = {"BTCUSDT": float(btc)}
    # 23 alts + BTC = 24. `same` includes BTC if BTC matches the side.
    btc_up = btc > 0
    need_alts = max(0, int(same) - (1 if (btc_up and btc > 0) or (not btc_up and btc < 0) else 0))
    for i, c in enumerate(coins):
        if i < need_alts:
            out[f"{c}USDT"] = 1.2 if btc_up else -1.2
        else:
            out[f"{c}USDT"] = float(other)
    return out


def test_ref_open_ignores_pre_midnight():
    mid = 1_000_000
    bars = [_bar(mid - 3_600_000, 100.0), _bar(mid, 110.0)]
    assert cn_session_ref_open(bars, midnight_ms=mid) == 110.0
    assert cn_session_ref_open([_bar(mid - 1, 99.0)], midnight_ms=mid) == 0.0
    assert cn_session_ref_open([], bars_3m=[_bar(mid + 180_000, 108.0)], midnight_ms=mid) == 108.0


def test_session_change_pct():
    assert abs(session_change_pct(110.0, 100.0) - 10.0) < 1e-9
    assert session_change_pct(0.0, 100.0) is None


def test_vote_deadzone():
    assert vote_dir(0.19, 0.20) == "FLAT"
    assert vote_dir(0.21, 0.20) == "UP"
    assert vote_dir(-0.21, 0.20) == "DOWN"


def test_consensus_needs_19_and_btc_lead():
    ch = _fill_universe(btc=1.0, same=19, other=-0.5)
    snap = classify_cn_session_breadth(ch, dead=0.20, same_need=19, valid_need=20)
    assert snap.consensus is True
    assert snap.btc_dir == "UP"
    assert snap.n_same >= 19
    assert open_alignment("LONG", snap) == "same"
    assert open_alignment("SHORT", snap) == "reverse"

    ch17 = _fill_universe(btc=1.0, same=17, other=-0.5)
    snap17 = classify_cn_session_breadth(ch17, dead=0.20, same_need=19, valid_need=20)
    assert snap17.consensus is False
    assert open_alignment("SHORT", snap17) == "none"


def test_no_btc_no_consensus():
    ch = {f"AAA{i}USDT": 1.5 for i in range(24)}
    snap = classify_cn_session_breadth(ch, dead=0.20, same_need=19, valid_need=20)
    assert snap.btc_dir == "FLAT"
    assert snap.consensus is False


def test_sparse_coverage_unknown():
    ch = {"BTCUSDT": 1.0, "ETHUSDT": 1.0, "SOLUSDT": 1.0}
    snap = classify_cn_session_breadth(ch, dead=0.20, same_need=19, valid_need=20)
    assert snap.mode == "UNKNOWN"
    assert snap.consensus is False


def test_reverse_mult_never_easier(monkeypatch):
    monkeypatch.setenv("V5_CN_BREADTH_REVERSE_OMEGA_MULT", "0.7")
    assert reverse_omega_mult() == 1.0
    monkeypatch.setenv("V5_CN_BREADTH_REVERSE_OMEGA_MULT", "1.5")
    assert reverse_omega_mult() == 1.5


def test_open_quality_same_side_unchanged(monkeypatch):
    monkeypatch.setenv("V5_CN_BREADTH_ENABLE", "1")
    monkeypatch.setenv("V5_CN_BREADTH_REVERSE_OMEGA_MULT", "1.5")
    monkeypatch.setenv("OPEN_ALLOW_TIERS", "SAB")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA", "1.0")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA_TIER_B", "1.5")
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "25")
    monkeypatch.setenv("V5_FLAT_BLOCK_ALL", "0")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "0")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "0")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "0")
    monkeypatch.setenv("V5_SL_COOLDOWN_ENABLE", "0")
    monkeypatch.setenv("V5_BTC_MOMENTUM_GATE_ENABLE", "0")
    _reset_bm()
    BreadthManager.get_instance().update(change_pct=_fill_universe(btc=1.0, same=21, other=-0.4))
    ok, reason = oq.evaluate_open_quality(
        1.6, symbol="ETHUSDT", side="LONG", tier="B",
        btc_bias="LONG", symbol_bias="LONG",
    )
    assert ok is True, reason
    _reset_bm()


def test_open_quality_reverse_raises_floor(monkeypatch):
    monkeypatch.setenv("V5_CN_BREADTH_ENABLE", "1")
    monkeypatch.setenv("V5_CN_BREADTH_REVERSE_OMEGA_MULT", "1.5")
    monkeypatch.setenv("OPEN_ALLOW_TIERS", "SAB")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA", "1.0")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA_TIER_B", "1.5")
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "25")
    monkeypatch.setenv("V5_FLAT_BLOCK_ALL", "0")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "0")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "0")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "0")
    monkeypatch.setenv("V5_SL_COOLDOWN_ENABLE", "0")
    monkeypatch.setenv("V5_BTC_MOMENTUM_GATE_ENABLE", "0")
    monkeypatch.setenv("V5_MR_DRIFT_BLOCK_ENABLE", "0")
    _reset_bm()
    BreadthManager.get_instance().update(change_pct=_fill_universe(btc=1.0, same=21, other=-0.4))
    ok, reason = oq.evaluate_open_quality(
        1.6, symbol="ETHUSDT", side="SHORT", tier="B",
        btc_bias="SHORT", symbol_bias="SHORT",
    )
    assert ok is False
    assert "CnBreadthReverse" in reason
    ok2, reason2 = oq.evaluate_open_quality(
        2.30, symbol="ETHUSDT", side="SHORT", tier="B",
        btc_bias="SHORT", symbol_bias="SHORT",
    )
    assert ok2 is True, reason2
    _reset_bm()


def test_pinned_keys():
    from engine.live.runtime_pin import LIVE_PINNED_KEYS
    assert "V5_CN_SESSION_PCT" in LIVE_PINNED_KEYS
    assert "V5_CN_BREADTH_MIN_SAME" in LIVE_PINNED_KEYS
    assert "V5_CN_BREADTH_REVERSE_OMEGA_MULT" in LIVE_PINNED_KEYS
    assert "V5_MR_DRIFT_BLOCK_ENABLE" in LIVE_PINNED_KEYS
    assert "V5_P0_DIRECTIONAL_GUARD" in LIVE_PINNED_KEYS
    assert "V5_TREND_ATTACK_LEV_ENABLE" in LIVE_PINNED_KEYS
    assert "V5_TREND_LATE_BARS" in LIVE_PINNED_KEYS
    assert "V5_P0_TREND_LEV_CAP" in LIVE_PINNED_KEYS
    assert "V5_BTC_SHOCK_REVERSAL_ENABLE" in LIVE_PINNED_KEYS
