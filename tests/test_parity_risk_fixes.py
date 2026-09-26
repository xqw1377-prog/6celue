from engine.backtest import signal_to_entry_bar
from engine.live.runtime_pin import LIVE_PINNED_KEYS, restore_pinned_env, snapshot_pinned_env


def test_signal_to_entry_bar_zero_confirm_next_bar():
    assert signal_to_entry_bar(10, 0) == 11
    assert signal_to_entry_bar(10, 1) == 11
    assert signal_to_entry_bar(10, 4) == 14


def test_runtime_pin_restores_after_dotenv(monkeypatch):
    monkeypatch.setenv("V5_LIVE_CONFIG_PIN", "1")
    monkeypatch.setenv("OPEN_ALLOW_TIERS", "SAB")
    monkeypatch.setenv("V5_DAILY_LOSS_BREAKER_ENABLE", "1")
    pinned = snapshot_pinned_env(LIVE_PINNED_KEYS)
    monkeypatch.setenv("OPEN_ALLOW_TIERS", "SA")
    monkeypatch.setenv("V5_DAILY_LOSS_BREAKER_ENABLE", "0")
    restore_pinned_env(pinned)
    import os
    assert os.environ["OPEN_ALLOW_TIERS"] == "SAB"
    assert os.environ["V5_DAILY_LOSS_BREAKER_ENABLE"] == "1"
    assert "V5_ALLOW_BTC_TRADING" in LIVE_PINNED_KEYS
    assert "V5_BTC_REVERSAL_MIN_HOLD_BARS" in LIVE_PINNED_KEYS
    assert "V5_COUNTER_TREND_BE_MIN_R" in LIVE_PINNED_KEYS
    assert "V5_CN_SESSION_PCT" in LIVE_PINNED_KEYS
    assert "V5_CN_BREADTH_REVERSE_OMEGA_MULT" in LIVE_PINNED_KEYS
    assert "V5_MR_DRIFT_BLOCK_ENABLE" in LIVE_PINNED_KEYS
    assert "V5_TREND_LATE_BARS" in LIVE_PINNED_KEYS
    assert "V5_P0_DIRECTIONAL_GUARD" in LIVE_PINNED_KEYS
    assert "V5_P0_BTC_RET_MIN" in LIVE_PINNED_KEYS
    assert "V5_P0_BTC_ALIGN_SHARE" in LIVE_PINNED_KEYS
    assert "V5_TREND_ATTACK_LEV_ENABLE" in LIVE_PINNED_KEYS
    assert "V5_P0_TREND_LEV_CAP" in LIVE_PINNED_KEYS
    assert "V5_OPEN_MIN_LEVERAGE" in LIVE_PINNED_KEYS
    assert "V5_P0_TREND_REQUIRE_INVALIDATION" in LIVE_PINNED_KEYS
    assert "V5_P0_ALIGNED_MR" in LIVE_PINNED_KEYS
    assert "V5_P0_MR_PREMISE" in LIVE_PINNED_KEYS
    assert "V5_P0_MR_PREMISE_LEDGER" in LIVE_PINNED_KEYS
    assert "V5_P0_OFF_EDGE_ENABLE" in LIVE_PINNED_KEYS
    assert "V5_JUDGMENT_ROUTER" in LIVE_PINNED_KEYS
    assert "V5_JUDGMENT_ROUTER_ROUTE" in LIVE_PINNED_KEYS
    assert "V5_JUDGMENT_ROUTER_EXIT" in LIVE_PINNED_KEYS
    assert "V5_BTC_SHOCK_REVERSAL_ENABLE" in LIVE_PINNED_KEYS
    assert "V5_BTC_SHOCK_ABS_FLOOR" in LIVE_PINNED_KEYS
    assert "V5_BTC_REVERSAL_ENABLE" in LIVE_PINNED_KEYS
    assert "V5_ENGINE_HANDOVER_ENABLE" in LIVE_PINNED_KEYS
    assert "V5_BOOK_SPINE_ENABLE" in LIVE_PINNED_KEYS
    assert "V5_BOOK_SPINE_ENTER_N" in LIVE_PINNED_KEYS
