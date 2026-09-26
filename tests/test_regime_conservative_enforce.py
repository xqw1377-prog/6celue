import json
import time

from engine.regime_trace import regime_enforce_should_block, write_regime_live_snapshot


def test_regime_enforce_blocks_when_conservative(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_REGIME_CONSERVATIVE_ENFORCE", "1")
    snap = {
        "ts": time.time(),
        "conservative_recommended": True,
        "data_insufficient": False,
        "inputs_hash": "abc123",
        "ref_symbol": "BTCUSDT",
        "reason_codes": ["OMEGA_DISP_SHORT_GT_LONG"],
    }
    write_regime_live_snapshot(tmp_path, snap)
    blocked, reason = regime_enforce_should_block(state_dir=tmp_path)
    assert blocked is True
    assert "BlockedByRegimeOverlay" in reason


def test_regime_enforce_off_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("V5_REGIME_CONSERVATIVE_ENFORCE", raising=False)
    snap = {
        "ts": time.time(),
        "conservative_recommended": True,
        "data_insufficient": False,
        "inputs_hash": "abc123",
        "ref_symbol": "BTCUSDT",
    }
    write_regime_live_snapshot(tmp_path, snap)
    blocked, reason = regime_enforce_should_block(state_dir=tmp_path)
    assert blocked is False
    assert reason == ""


def test_regime_enforce_blocks_on_missing_snapshot_unknown_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_REGIME_CONSERVATIVE_ENFORCE", "1")
    monkeypatch.delenv("V5_REGIME_UNKNOWN_BLOCK", raising=False)
    blocked, reason = regime_enforce_should_block(state_dir=tmp_path)
    assert blocked is True
    assert "RegimeOverlay:UNKNOWN" in reason


def test_regime_enforce_does_not_block_on_heartbeat_write_lag(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_REGIME_CONSERVATIVE_ENFORCE", "1")
    monkeypatch.setenv("V5_REGIME_LIVE_MAX_AGE_SEC", "60")
    snap = {
        "ts": time.time() - 3600,
        "conservative_recommended": False,
        "data_insufficient": False,
        "ref_symbol": "BTCUSDT",
    }
    write_regime_live_snapshot(tmp_path, snap)
    blocked, reason = regime_enforce_should_block(state_dir=tmp_path)
    assert blocked is False
    assert reason == ""


def test_regime_enforce_unknown_block_can_be_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_REGIME_CONSERVATIVE_ENFORCE", "1")
    monkeypatch.setenv("V5_REGIME_UNKNOWN_BLOCK", "0")
    blocked, _ = regime_enforce_should_block(state_dir=tmp_path)
    assert blocked is False


def test_regime_enforce_ignores_non_btc_ref(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_REGIME_CONSERVATIVE_ENFORCE", "1")
    snap = {
        "ts": time.time(),
        "conservative_recommended": True,
        "data_insufficient": False,
        "ref_symbol": "AAVEUSDT",
    }
    write_regime_live_snapshot(tmp_path, snap)
    blocked, _ = regime_enforce_should_block(state_dir=tmp_path)
    assert blocked is False


def test_assess_regime_without_omegas_skips_omega_term():
    import random

    random.seed(7)
    rising_vol = [100.0]
    for _ in range(400):
        rising_vol.append(rising_vol[-1] * (1 + random.gauss(0, 0.001)))
    for _ in range(120):
        rising_vol.append(rising_vol[-1] * (1 + random.gauss(0, 0.004)))
    asm = __import__("engine.regime_trace", fromlist=["assess_regime"]).assess_regime(
        prices=rising_vol,
        omegas=[],
        short_n=120,
        long_n=400,
        vol_ratio_trigger=1.35,
        omega_disp_trigger=1.45,
    )
    assert asm["data_insufficient"] is False
    assert asm["omega_source"] == "unavailable"
    assert "OMEGA_DISP_SHORT_GT_LONG" not in asm["reason_codes"]
    assert asm["rv_ratio"] > 1.35
    assert asm["conservative_recommended"] is True


def test_hysteresis_latches_below_enter_until_exit():
    from engine.regime_trace import apply_conservative_hysteresis

    assert apply_conservative_hysteresis(
        raw_recommended=True, rv_ratio=1.44, enter_trigger=1.35, prev_latched=False,
    ) is True
    assert apply_conservative_hysteresis(
        raw_recommended=False, rv_ratio=1.30, enter_trigger=1.35, prev_latched=True,
    ) is True
    assert apply_conservative_hysteresis(
        raw_recommended=False, rv_ratio=1.20, enter_trigger=1.35, prev_latched=True,
    ) is False


def test_overlay_skips_conservative_veto_when_portfolio_enforce(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_REGIME_CONSERVATIVE_ENFORCE", "1")
    monkeypatch.setenv("V5_PORTFOLIO_REGIME_ENFORCE", "1")
    write_regime_live_snapshot(tmp_path, {
        "ts": time.time(),
        "conservative_recommended": True,
        "data_insufficient": False,
        "inputs_hash": "abc123",
        "ref_symbol": "BTCUSDT",
        "reason_codes": ["VOL_SHORT_GT_LONG"],
    })
    blocked, reason = regime_enforce_should_block(state_dir=tmp_path)
    assert blocked is False
    assert reason == ""


def test_overlay_still_blocks_unknown_when_portfolio_enforce(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_REGIME_CONSERVATIVE_ENFORCE", "1")
    monkeypatch.setenv("V5_PORTFOLIO_REGIME_ENFORCE", "1")
    blocked, reason = regime_enforce_should_block(state_dir=tmp_path)
    assert blocked is True
    assert "UNKNOWN" in reason


def test_choose_ref_symbol_never_falls_back_to_alts():
    from engine.regime_trace import choose_ref_symbol

    assert choose_ref_symbol(["AAVEUSDT", "DOGEUSDT"], "") == "BTCUSDT"
    assert choose_ref_symbol(["AAVEUSDT", "DOGEUSDT"], "ETHUSDT") == "BTCUSDT"


def test_btc_observer_close_series_dedup_and_order():
    from engine.live import btc_observer as obs

    obs._BTC_CLOSES.clear()
    obs.record_close(1000, 50.0)
    obs.record_close(1000, 51.0)  # dup
    obs.record_close(900, 49.0)  # out-of-order
    obs.record_close(2000, 52.0)
    closes = obs.recent_closes(10)
    assert closes == [50.0, 52.0]
    assert obs.last_close_ts_ms() == 2000


class _HistState:
    def __init__(self, last_ts: float, price: float = 65000.0):
        self.price_history = {"BTCUSDT": [(last_ts, price), (last_ts + 1.0, price + 1.0)]}
        self.omega_history = {"BTCUSDT": [(last_ts, 1.2), (last_ts + 1.0, 1.3)]}


def test_resolve_prefers_observer_when_btc_not_traded_and_hist_stale():
    from engine.live import btc_observer as obs
    from engine.regime_trace import resolve_regime_ref_series

    now = 1_787_714_000.0
    obs._BTC_CLOSES.clear()
    obs.record_close(int((now - 60.0) * 1000), 79400.0)
    obs.record_close(int(now * 1000), 79450.0)
    prices, omegas, src, last = resolve_regime_ref_series(
        state=_HistState(now - 70 * 86400),
        ref_symbol="BTCUSDT",
        active_symbols=["ETHUSDT", "SOLUSDT"],
        now=now,
        max_age_sec=900.0,
    )
    assert src == "btc_observer"
    assert prices == [79400.0, 79450.0]
    assert omegas == []
    assert abs(last - now) < 1.0


def test_resolve_uses_fresh_hist_only_when_btc_is_traded():
    from engine.live import btc_observer as obs
    from engine.regime_trace import resolve_regime_ref_series

    now = 1_787_714_000.0
    obs._BTC_CLOSES.clear()
    obs.record_close(int(now * 1000), 111000.0)
    prices, omegas, src, last = resolve_regime_ref_series(
        state=_HistState(now - 5.0, price=65000.0),
        ref_symbol="BTCUSDT",
        active_symbols=["BTCUSDT", "ETHUSDT"],
        now=now,
        max_age_sec=900.0,
    )
    assert src == "state_history"
    assert prices[-1] == 65001.0
    assert omegas[-1] == 1.3
    assert last > now - 10.0


def test_conservative_evidence_marks_stale_series_unknown(tmp_path):
    from engine.regime_trace import conservative_evidence_from_snapshot, write_regime_live_snapshot

    now = time.time()
    write_regime_live_snapshot(tmp_path, {
        "ts": now,
        "conservative_recommended": True,
        "conservative_latched": True,
        "data_insufficient": False,
        "ref_symbol": "BTCUSDT",
        "series_last_ts": now - 70 * 86400,
        "reason_codes": ["VOL_SHORT_GT_LONG"],
        "assessment": {"rv_ratio": 1.436916},
    })
    from engine.regime_trace import read_regime_live_snapshot

    ev = conservative_evidence_from_snapshot(read_regime_live_snapshot(tmp_path), now=now)
    assert ev.unknown is True
    assert "series_stale" in ev.reason_codes


def test_conservative_evidence_write_lag_is_not_unknown(tmp_path):
    from engine.regime_trace import conservative_evidence_from_snapshot, write_regime_live_snapshot, read_regime_live_snapshot

    now = time.time()
    write_regime_live_snapshot(tmp_path, {
        "ts": now - 400.0,
        "conservative_recommended": False,
        "conservative_latched": False,
        "data_insufficient": False,
        "ref_symbol": "BTCUSDT",
        "series_last_ts": now - 30.0,
        "reason_codes": [],
        "assessment": {"rv_ratio": 1.12},
    })
    ev = conservative_evidence_from_snapshot(read_regime_live_snapshot(tmp_path), now=now)
    assert ev.unknown is False
    assert ev.recommended is False
    assert "snapshot_write_lag" in ev.reason_codes


def test_regime_enforce_still_blocks_insufficient_even_if_file_is_old(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_REGIME_CONSERVATIVE_ENFORCE", "1")
    write_regime_live_snapshot(tmp_path, {
        "ts": time.time() - 400.0,
        "conservative_recommended": False,
        "data_insufficient": True,
        "market_data": "UNKNOWN",
        "ref_symbol": "BTCUSDT",
        "reason_codes": ["BTC_SERIES_STALE"],
    })
    blocked, reason = regime_enforce_should_block(state_dir=tmp_path)
    assert blocked is True
    assert "UNKNOWN" in reason
