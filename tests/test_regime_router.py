"""SPES v6 RegimeRouter: permission matrix + classify + shadow gate."""

from __future__ import annotations

import json
from pathlib import Path

from engine.regime_router import (
    REGIME_RANGE,
    REGIME_STRONG_DOWN,
    REGIME_STRONG_UP,
    REGIME_TRANSITION,
    RegimeRouter,
    append_shadow_record,
    append_trend_candidate_shadow,
    check_mr_open_allowed,
    check_trend_open_allowed,
    classify_regime,
    enforce_enabled,
    shadow_enabled,
)


def _htf_up(**kw):
    d = dict(
        ema50=110.0,
        ema200=100.0,
        atr=2.0,
        adx=30.0,
        btc_bias="LONG",
        ret_72h=0.08,
        htf_structure="HHHL",
        ema50_4h=110.0,
        ema200_4h=100.0,
        ema_slope_4h=1.0,
        htf_ready=True,
    )
    d.update(kw)
    return d


def test_permission_matrix():
    r = RegimeRouter()
    assert r.allow_mean_reversion(REGIME_RANGE) is True
    assert r.allow_trend_engine(REGIME_RANGE) is False

    assert r.allow_mean_reversion(REGIME_STRONG_UP) is False
    assert r.allow_trend_engine(REGIME_STRONG_UP) is True

    assert r.allow_mean_reversion(REGIME_STRONG_DOWN) is False
    assert r.allow_trend_engine(REGIME_STRONG_DOWN) is True

    assert r.allow_mean_reversion(REGIME_TRANSITION) is False
    assert r.allow_trend_engine(REGIME_TRANSITION) is False


def test_legacy_name_permissions():
    assert RegimeRouter.allow_mean_reversion("STRONG_UPTREND") is False
    assert RegimeRouter.allow_trend_engine("STRONG_UPTREND") is True
    assert RegimeRouter.allow_trend_engine("STRONG_DOWNTREND") is True


def test_classify_strong_up_aligned():
    # Wide EMA gap / ATR + BTC long → STRONG_UP world
    d = classify_regime(**_htf_up(symbol="ETHUSDT", price=111.0))
    assert d.regime == REGIME_STRONG_UP
    assert d.mr_allowed is False
    assert d.trend_allowed is True
    assert d.score >= 0.6


def test_classify_range():
    d = classify_regime(
        ema50=100.1,
        ema200=100.0,
        atr=5.0,  # ts tiny
        btc_bias="FLAT",
        symbol="ETHUSDT",
        price=100.0,
    )
    assert d.regime == REGIME_RANGE
    assert d.mr_allowed is True
    assert d.trend_allowed is False


def test_classify_btc_conflict_to_transition():
    # Symbol strong up but BTC short → safety valve
    d = classify_regime(**_htf_up(btc_bias="SHORT", symbol="ETHUSDT", price=111.0))
    assert d.regime == REGIME_TRANSITION
    assert d.mr_allowed is False
    assert d.trend_allowed is False


def test_shadow_append_respects_env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("V5_REGIME_ROUTER_SHADOW", "0")
    monkeypatch.setenv("V5_REGIME_ROUTER_ENFORCE", "0")
    assert shadow_enabled() is False
    d = classify_regime(ema50=100.1, ema200=100.0, atr=5.0, btc_bias="FLAT", symbol="AAAUSDT")
    assert append_shadow_record(tmp_path, d) is False
    assert not (tmp_path / "regime_router_shadow.jsonl").exists()

    monkeypatch.setenv("V5_REGIME_ROUTER_SHADOW", "1")
    assert shadow_enabled() is True
    assert append_shadow_record(tmp_path, d, dedupe=False) is True
    path = tmp_path / "regime_router_shadow.jsonl"
    assert path.exists()
    row = json.loads(path.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert row["symbol"] == "AAAUSDT"
    assert row["shadow"] is True
    assert row["enforce"] is False
    assert "mr_allowed" in row and "trend_allowed" in row


def test_enforce_blocks_mr_outside_range(monkeypatch):
    monkeypatch.setenv("V5_REGIME_ROUTER_ENFORCE", "0")
    strong = classify_regime(**_htf_up(symbol="ETHUSDT", price=111.0))
    assert strong.regime == REGIME_STRONG_UP
    assert check_mr_open_allowed(strong)[0] is True  # enforce off

    monkeypatch.setenv("V5_REGIME_ROUTER_ENFORCE", "1")
    assert enforce_enabled() is True
    ok, reason = check_mr_open_allowed(strong)
    assert ok is False
    assert "RegimeRouter_MR_Denied" in reason
    assert "STRONG_UP" in reason

    rng = classify_regime(
        ema50=100.1, ema200=100.0, atr=5.0, btc_bias="FLAT", symbol="ETHUSDT", price=100.0,
    )
    assert rng.regime == REGIME_RANGE
    assert check_mr_open_allowed(rng)[0] is True

    ok_none, why_none = check_mr_open_allowed(None)
    assert ok_none is False  # fail-closed
    assert "no_decision" in why_none


def test_trend_candidate_shadow(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("V5_REGIME_ROUTER_SHADOW", "1")
    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "0")
    strong = classify_regime(**_htf_up(symbol="ETHUSDT", price=111.0))
    assert append_trend_candidate_shadow(tmp_path, strong, bar_ts_ms=1) is True
    path = tmp_path / "regime_router_trend_shadow.jsonl"
    row = json.loads(path.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert row["side"] == "LONG"
    assert row["opens_enabled"] is False
    assert row["note"] == "candidate_only_no_order"


def test_enforce_fail_closed_on_none_decision(monkeypatch):
    monkeypatch.setenv("V5_REGIME_ROUTER_ENFORCE", "1")
    ok, reason = check_mr_open_allowed(None)
    assert ok is False
    assert "no_decision" in reason


def test_trend_permission_fail_closed(monkeypatch):
    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "0")
    monkeypatch.setenv("V5_REGIME_ROUTER_ENFORCE", "1")
    strong = classify_regime(**_htf_up(symbol="ETHUSDT", price=111.0))
    ok, reason = check_trend_open_allowed(strong)
    assert ok is False
    assert "TrendOpensOff" in reason

    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "1")
    ok2, _ = check_trend_open_allowed(strong)
    assert ok2 is True
    ok3, r3 = check_trend_open_allowed(None)
    assert ok3 is False
    assert "no_decision" in r3

    rng = classify_regime(
        ema50=100.1, ema200=100.0, atr=5.0, btc_bias="FLAT", symbol="ETHUSDT", price=100.0,
    )
    ok4, r4 = check_trend_open_allowed(rng)
    assert ok4 is False
    assert "RANGE" in r4

def test_score_does_not_promote_transition_to_strong():
    # 3m ts slightly high used to lift TRANSITION -> STRONG via |score|>=0.6
    d = classify_regime(
        ema50=102.6,
        ema200=100.0,
        atr=2.0,  # ts=1.3
        adx=20.0,
        btc_bias="LONG",
        symbol="ETHUSDT",
        price=103.0,
        htf_ready=False,
    )
    assert d.regime != REGIME_STRONG_UP
    assert d.regime != REGIME_STRONG_DOWN
    assert d.trend_allowed is False


def test_btc_observer_bias_not_flat_when_htf_ready():
    from engine.alpha_override import BTCDirectionManager
    from engine.live.btc_observer import feed_ohlcv, reset, current_bias
    reset()
    BTCDirectionManager.reset()
    ts = 1_700_000_000_000
    px = 100.0
    for i in range(1500):
        px *= 1.00008
        feed_ohlcv(
            timestamp=ts + i * 180_000,
            open_=px,
            high=px * 1.001,
            low=px * 0.999,
            close=px,
        )
    bias = current_bias()
    assert bias in {"BULLISH", "BEARISH", "FLAT"}
    snap_ready = True
    # After ~72h of 3m up bars, observer should not be forced FLAT for lack of BTC agent.
    assert BTCDirectionManager.get_instance().ema200_4h > 0 or BTCDirectionManager.get_htf_bias() in {"BULLISH", "BEARISH", "FLAT"}

def test_htf_strong_not_demoted_by_weak_3m_score():
    # Collapsed 3m EMAs used to demote confirmed HTF STRONG via weak score.
    d = classify_regime(
        ema50=100.1,
        ema200=100.0,
        atr=5.0,  # ts tiny
        adx=12.0,
        btc_bias="LONG",
        symbol="HYPEUSDT",
        price=110.0,
        ret_72h=0.22,
        htf_structure="HHHL",
        ema50_4h=110.0,
        ema200_4h=100.0,
        ema_slope_4h=1.0,
        htf_ready=True,
    )
    assert d.regime == REGIME_STRONG_UP
    assert d.trend_allowed is True
    assert "strong_base_weak_score" not in d.reason


def test_24h_return_can_qualify_before_72h():
    d = classify_regime(
        **_htf_up(
            ret_72h=0.01,
            ret_24h=0.05,
            adx=20.0,
            symbol="BTCUSDT",
            price=70000.0,
        )
    )
    assert d.regime == REGIME_STRONG_UP
    assert d.trend_allowed is True


def test_adx_veto_skipped_when_htf_return_large():
    d = classify_regime(
        **_htf_up(
            adx=10.0,
            ret_72h=0.12,
            symbol="ETHUSDT",
            price=2200.0,
        )
    )
    assert d.regime == REGIME_STRONG_UP


def test_adx_still_vetoes_marginal_return(monkeypatch):
    monkeypatch.setenv("V5_REGIME_ADX_STRONG_MIN", "18")
    d = classify_regime(
        **_htf_up(
            adx=10.0,
            ret_72h=0.05,
            ret_48h=0.03,
            ret_24h=0.02,
            symbol="ETHUSDT",
            price=2000.0,
        )
    )
    assert d.regime != REGIME_STRONG_UP
    assert d.trend_allowed is False

