"""Final stop-risk for four open types, through queue restore, snapshot, and reservation.

The discount is applied once to the configured risk unit. An already reduced
position_risk_pct must not be halved again. Queue restore keeps the source.
"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from engine.live.confirm_queue import restore_into_trader, upsert_from_trader
from engine.live.mr_cluster import unit_risk_usd
from engine.live.order_intent import reconstruct_trade_event, snapshot_trade_event
from engine.live.portfolio_risk_budget import (
    admit_new_risk,
    headroom_gates_size,
    max_qty_for_risk,
    planned_risk_usd,
    reset_for_tests,
)
from engine.orthogonal.directional_guard import apply_open_risk_once, open_risk_multiplier
from engine.trader import EventType, Side, TradeEvent


ENTRY = 100.0
STOP = 99.0
WALLET = 200.0


def _pending(source: str, *, rs_fill: bool):
    now = time.time()

    class Pending:
        coin = "ETH"
        _pending_signal_bar = 1
        _pending_signal_id = f"ETHUSDT|MR|1|LONG|{source or 'edge'}"
        _pending_signal_side = Side.LONG
        _bar_idx = 8
        _pending_confirm_count = 4
        _pending_required_confirm_bars = 4
        _pending_created_at = now
        _pending_expires_at = now + 10_000
        _pending_origin_engine = "MR"
        _pending_entry_mode = "MR_EDGE"
        _pending_entry_source = source
        _pending_impulse_switch_side = ""
        _pending_sizing_source = source
        _pending_rs_fill = rs_fill
        _pending_stage = "CONFIRMED"
        _position = None

    return Pending()


def _blank():
    class Blank:
        _pending_signal_bar = -1
        _position = None
        _bar_idx = 8

    return Blank()


def _writer(tmp_path):
    (tmp_path / "equity_hwm.json").write_text(
        json.dumps({"peak_equity": WALLET, "updated_ts": 1.0}),
        encoding="utf-8",
    )
    now = time.time()
    state = SimpleNamespace(
        positions_book_status="AUTHORITATIVE",
        positions_book_ts=now,
        balance=SimpleNamespace(
            total_balance=WALLET,
            unrealized_pnl=0.0,
            sync_ok=True,
            timestamp=now,
        ),
        exchange_positions={},
        trades=[],
        agents={},
    )
    return SimpleNamespace(_state=state, _dir=str(tmp_path))


@pytest.fixture
def _risk_env(monkeypatch, tmp_path):
    reset_for_tests()
    monkeypatch.setenv("V5_LIVE_RISK_PCT", "0.02")
    monkeypatch.setenv("V5_P0_ALIGNED_MR_SIZE_MULT", "0.5")
    monkeypatch.setenv("V5_RS_FILL_RISK_MULT", "0.5")
    monkeypatch.setenv("V5_RISK_TAKER_FEE", "0")
    monkeypatch.setenv("V5_RISK_STOP_SLIPPAGE", "0")
    monkeypatch.setenv("V5_RISK_ENTRY_SLIPPAGE", "0")
    monkeypatch.setenv("V5_KILL_SWITCH_MAX_DRAWDOWN_PCT", "0.25")
    monkeypatch.delenv("V5_RISK_HEADROOM_SIZE_GATE", raising=False)
    yield
    reset_for_tests()


@pytest.mark.parametrize(
    ("source", "rs_fill", "cap"),
    [
        ("", False, 4.0),
        ("P0_ALIGNED_MR", False, 2.0),
        ("", True, 2.0),
        ("P0_ALIGNED_MR", True, 1.0),
    ],
)
def test_four_opens_reserve_the_discounted_stop_risk_once(_risk_env, tmp_path, source, rs_fill, cap):
    armed = _pending(source, rs_fill=rs_fill)
    upsert_from_trader(armed, tmp_path)
    restored = _blank()
    item = restore_into_trader(restored, symbol="ETHUSDT", state_dir=tmp_path)
    assert item is not None
    assert str(getattr(restored, "_pending_entry_source", "") or "") == source
    assert bool(getattr(restored, "_pending_rs_fill", False)) is rs_fill

    # Permission relabels entry_mode to MR_EDGE. The source fields stay.
    evt = TradeEvent(
        event=EventType.OPEN_LONG,
        coin="ETH",
        timestamp="t",
        bar_index=1,
        side=Side.LONG,
        entry_price=ENTRY,
        stop_loss=STOP,
        entry_mode="MR_EDGE",
        entry_source=str(restored._pending_entry_source or ""),
        sizing_source=str(getattr(restored, "_pending_sizing_source", "") or ""),
        rs_fill=bool(getattr(restored, "_pending_rs_fill", False)),
        position_risk_pct=0.02,
    )
    # An upstream ratio that was already halved must not be halved again.
    if source == "P0_ALIGNED_MR" and not rs_fill:
        evt.position_risk_pct = 0.01

    snap = snapshot_trade_event(evt, evt_side="LONG")
    rebuilt = reconstruct_trade_event(snap)
    worker_mult = open_risk_multiplier({
        "entry_mode": rebuilt.entry_mode,
        "entry_source": rebuilt.entry_source,
        "sizing_source": rebuilt.sizing_source,
        "rs_fill": rebuilt.rs_fill,
    })
    unit = unit_risk_usd(WALLET)
    assert unit == pytest.approx(4.0)
    planned_cap = apply_open_risk_once(unit, rebuilt)
    assert planned_cap == pytest.approx(cap)
    assert planned_cap == pytest.approx(unit * worker_mult)
    # Applying the same function again does not stack another discount.
    assert apply_open_risk_once(unit, rebuilt) == pytest.approx(cap)

    qty = max_qty_for_risk(ENTRY, STOP, planned_cap)
    planned = planned_risk_usd(ENTRY, STOP, qty)
    assert qty == pytest.approx(cap)
    assert planned == pytest.approx(cap)
    assert abs(qty * abs(ENTRY - STOP)) == pytest.approx(cap)

    w = _writer(tmp_path)
    ok, why, _ = admit_new_risk(
        key=f"K-{source or 'edge'}-{int(rs_fill)}",
        symbol="ETHUSDT",
        side="LONG",
        engine="MR",
        planned_risk=planned,
        state_writer=w,
        state_dir=tmp_path,
        qty=qty,
        entry=ENTRY,
        stop=STOP,
        allowed=planned_cap,
    )
    assert ok, why
    ledger = json.loads((tmp_path / "risk_reservations.json").read_text(encoding="utf-8"))
    reserved = list(ledger["reservations"].values())[-1]
    assert reserved["risk_usd"] == pytest.approx(cap)
    assert reserved["qty"] == pytest.approx(cap)


def test_headroom_gate_off_admits_overlap_and_on_rejects_it(_risk_env, tmp_path, monkeypatch):
    """Production default stays off. This only contrasts the two settings."""
    w = _writer(tmp_path)
    assert headroom_gates_size() is False
    assert admit_new_risk(
        key="A", symbol="ETHUSDT", side="LONG", engine="MR",
        planned_risk=30.0, state_writer=w, state_dir=tmp_path, qty=30, entry=100, stop=99,
    )[0]
    assert admit_new_risk(
        key="B", symbol="BTCUSDT", side="SHORT", engine="MR",
        planned_risk=30.0, state_writer=w, state_dir=tmp_path, qty=30, entry=100, stop=99,
    )[0]

    reset_for_tests()
    monkeypatch.setenv("V5_RISK_HEADROOM_SIZE_GATE", "1")
    (tmp_path / "risk_reservations.json").unlink()
    w2 = _writer(tmp_path)
    assert headroom_gates_size() is True
    assert admit_new_risk(
        key="C", symbol="ETHUSDT", side="LONG", engine="MR",
        planned_risk=30.0, state_writer=w2, state_dir=tmp_path, qty=30, entry=100, stop=99,
    )[0]
    ok2, why2, _ = admit_new_risk(
        key="D", symbol="BTCUSDT", side="SHORT", engine="MR",
        planned_risk=30.0, state_writer=w2, state_dir=tmp_path, qty=30, entry=100, stop=99,
    )
    assert ok2 is False
    assert why2.startswith("PortfolioHeadroom")
