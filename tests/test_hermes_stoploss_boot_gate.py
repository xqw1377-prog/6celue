"""P0-C.0: boot/warmup must not Hermes-EXIT; latch survives restart; labels stay Hermes."""

from __future__ import annotations

import json

from engine.hermes_stoploss_audit import (
    maybe_stoploss_audit,
    persist_stoploss_latch,
    restore_stoploss_last_step,
)
from engine.live.phantom_close import CloseEvidence, apply_strategy_close_label, evidence_from_fills, select_close_fills
from engine.trader import EventType, Side, V4LiveTrader


def _ltc_kwargs(**extra):
    kw = dict(
        coin="LTC",
        side="LONG",
        pos_id="1790002440.0",
        entry_price=62.84,
        mark_price=62.14,
        stop_loss=60.74533333,
        initial_stop_loss=60.74533333,
        best_r=0.0,
        best_gain_pct=4.01,
        hold_bars=0,
        bar_ts_ms=1_790_009_317_240,
        now_ts=1_790_009_317.24,
        leverage=18.0,
        last_step_pct=0.0,
        last_audit_ts=0.0,
        policy_llm_enabled=False,
        snapshot_extra={
            "btc_trend_bias": "FLAT",
            "symbol_bias": "FLAT",
            "omega": 0.2807279276246566,
            "vol_ratio": 0.7811057883816069,
        },
    )
    extra_snap = extra.pop("snapshot_extra", None)
    if extra_snap:
        kw["snapshot_extra"].update(extra_snap)
    kw.update(extra)
    return kw


def _trader() -> V4LiveTrader:
    t = V4LiveTrader(
        coin="LTC",
        omega_low=0.0,
        omega_high=9999.0,
        edge_thr=0.0,
        use_kappa_filter=False,
        vol_max=9999.0,
        atr_sl=2.0,
        atr_period=14,
        trail_step=0.2,
        max_rr=3.0,
        cooldown=1,
        confirm_bars=1,
        max_hold_bars=100,
        risk_pct=0.05,
        cost_per_side=0.0006,
        stage1_roi=0.5,
        stage2_roi=1.0,
        stage3_roi=2.0,
    )
    t.live_leverage = 18
    t._bar_idx = 1500
    t._cur_atr = 0.4
    t._cur_omega = 0.2807279276246566
    t._cur_vol_ratio = 0.7811057883816069
    return t


def test_ltc_boot_warmup_cannot_exit(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("V5_HERMES_STOPLOSS_ENABLE", "1")
    monkeypatch.setenv("V5_HERMES_STOPLOSS_USE_LLM", "0")
    d = maybe_stoploss_audit(
        **_ltc_kwargs(
            snapshot_extra={"indicators_trusted": False, "adopt_exit_blocked": True},
        )
    )
    assert d is not None
    assert d.decision == "KEEP"
    assert d.latch_step is False
    assert "ENTRY_WEAK_EXIT" not in str(d.reason)
    assert "HERMES_EXIT_BLOCKED_UNTRUSTED" in str(d.reason)


def test_shallow_margin_loss_does_not_exit(monkeypatch, tmp_path):
    """About 20% margin loss may tighten. It must not market-exit."""
    monkeypatch.setenv("V5_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("V5_HERMES_STOPLOSS_ENABLE", "1")
    monkeypatch.setenv("V5_HERMES_STOPLOSS_USE_LLM", "0")
    d = maybe_stoploss_audit(
        **_ltc_kwargs(
            snapshot_extra={"indicators_trusted": True, "adopt_exit_blocked": False},
        )
    )
    assert d is not None
    assert d.decision == "TIGHTEN"
    assert "ENTRY_WEAK_EXIT" not in str(d.reason)


def test_hard_exit_still_fires_when_untrusted(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("V5_HERMES_STOPLOSS_ENABLE", "1")
    monkeypatch.setenv("V5_HERMES_STOPLOSS_USE_LLM", "0")
    d = maybe_stoploss_audit(
        **_ltc_kwargs(
            mark_price=60.90,
            snapshot_extra={"indicators_trusted": False, "adopt_exit_blocked": True},
        )
    )
    assert d is not None
    assert d.step_pct >= 50.0
    assert d.decision == "EXIT"


def test_latched_20_does_not_refire(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("V5_HERMES_STOPLOSS_ENABLE", "1")
    monkeypatch.setenv("V5_HERMES_STOPLOSS_USE_LLM", "0")
    first = maybe_stoploss_audit(
        **_ltc_kwargs(
            pos_id="1790002700.8244057",
            entry_price=62.89,
            mark_price=62.19,
            snapshot_extra={
                "omega": 1.3549609720995273,
                "vol_ratio": 1.3889099818661756,
                "indicators_trusted": True,
            },
        )
    )
    assert first is not None
    assert first.decision == "TIGHTEN"
    assert first.step_pct == 20.0
    again = maybe_stoploss_audit(
        **_ltc_kwargs(
            last_step_pct=float(first.step_pct),
            snapshot_extra={"indicators_trusted": False, "adopt_exit_blocked": True},
        )
    )
    assert again is None
    restored = restore_stoploss_last_step(coin="LTC", side="LONG", entry_time=1_790_002_440.0)
    assert restored >= 20.0


def test_jsonl_restore_ignores_boot_pos_id(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_STATE_DIR", str(tmp_path))
    audit = tmp_path / "hermes_audit" / "stoploss_audit.jsonl"
    audit.parent.mkdir(parents=True, exist_ok=True)
    audit.write_text(
        json.dumps(
            {
                "ts": 1_790_004_133.47,
                "coin": "LTC",
                "side": "LONG",
                "step_pct": 20.0,
                "decision": "TIGHTEN",
                "pos_id": "1790002700.8244057",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    step = restore_stoploss_last_step(coin="LTC", side="LONG", entry_time=1_790_002_440.0)
    assert step == 20.0


def test_adopt_restores_latch_and_heartbeat_does_not_exit(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("V5_HERMES_STOPLOSS_ENABLE", "1")
    monkeypatch.setenv("V5_HERMES_STOPLOSS_USE_LLM", "0")
    persist_stoploss_latch(
        coin="LTC",
        side="LONG",
        step_pct=20.0,
        ts=1_790_004_133.47,
        pos_id="1790002700.8244057",
    )
    t = _trader()
    t._history_from_parquet = True
    t._live_closed_bars = 0
    t.adopt_exchange_position(
        side=Side.LONG,
        entry_price=62.84,
        quantity=11.028,
        leverage=18,
        entry_time=1_790_002_440.0,
        mark_price=62.14,
        stop_loss=60.74533333,
    )
    pos = t._position
    assert pos is not None
    assert bool(getattr(pos, "_adopted_boot", False)) is True
    assert float(getattr(pos, "_hermes_sl_last_step", 0.0) or 0.0) >= 20.0
    events = t.maybe_hermes_stoploss_audit_by_mark(mark_price=62.14, now_ts=1_790_009_317.24)
    assert events == []


def test_untrusted_adopt_without_latch_cannot_exit(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("V5_HERMES_STOPLOSS_ENABLE", "1")
    monkeypatch.setenv("V5_HERMES_STOPLOSS_USE_LLM", "0")
    t = _trader()
    t._history_from_parquet = True
    t._live_closed_bars = 0

    class _Ready:
        ready = True

    t._amp_buf = _Ready()
    t.adopt_exchange_position(
        side=Side.LONG,
        entry_price=62.84,
        quantity=11.028,
        leverage=18,
        entry_time=1_790_002_440.0,
        mark_price=62.14,
        stop_loss=60.74533333,
    )
    events = t.maybe_hermes_stoploss_audit_by_mark(mark_price=62.14, now_ts=1_790_009_317.24)
    assert not any(getattr(e, "event", None) == EventType.CLOSE_HERMES_STOPLOSS for e in events)


def test_hermes_close_not_relabeled_exchange_stop():
    fills = [
        {
            "side": "SELL",
            "realizedPnl": "-7.83",
            "qty": "11.028",
            "price": "62.13",
            "time": 1_790_009_329_000,
            "orderId": 44170451267,
        }
    ]
    picked = select_close_fills(fills, local_side="LONG", entry_ts=1_790_002_440.0, local_qty=11.028)
    ev = evidence_from_fills(picked, local_qty=11.028)
    assert ev is not None
    assert ev.exit_reason == "CLOSE_STOP"
    apply_strategy_close_label(ev, "CLOSE_HERMES_STOPLOSS")
    assert ev.exit_reason == "CLOSE_HERMES_STOPLOSS"
    assert ev.exit_reason_cn == "hermes_stoploss"
    assert ev.filled_event_reason == "market_close:HERMES_STOPLOSS"
    untouched = CloseEvidence(exit_reason="CLOSE_STOP", exit_reason_cn="交易所止损")
    apply_strategy_close_label(untouched, "")
    assert untouched.exit_reason == "CLOSE_STOP"
    assert untouched.filled_event_reason == "market_close:EXCHANGE_STOP"
