"""Portfolio stop-dollar budget: headroom, stop recognition, risk ownership."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from engine.live import portfolio_risk_budget as prb


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    prb.reset_for_tests()
    for k in (
        "V5_RISK_TAKER_FEE",
        "V5_RISK_STOP_SLIPPAGE",
        "V5_RISK_ENTRY_SLIPPAGE",
        "V5_RISK_HEADROOM_BUFFER_USD",
        "V5_RISK_HEADROOM_BUFFER_PCT",
        "V5_TREND_MAX_OPENS_PER_WINDOW",
        "V5_TREND_MAX_SAME_SIDE",
        "V5_TREND_EPISODE_LOSS_PCT",
        "V5_RISK_HEADROOM_SIZE_GATE",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("V5_KILL_SWITCH_MAX_DRAWDOWN_PCT", "0.25")
    monkeypatch.setattr(prb, "_intent_inflight", lambda sym, now: False)
    yield
    prb.reset_for_tests()


def writer(tmp_path, *, equity=300.0, peak=300.0, positions=None, book="AUTHORITATIVE", sync_ok=True, bal_ts=None, book_ts=None):
    (tmp_path / "equity_hwm.json").write_text(json.dumps({"peak_equity": peak, "updated_ts": 1.0}), encoding="utf-8")
    now = time.time()
    st = SimpleNamespace(
        positions_book_status=book,
        positions_book_ts=now if book_ts is None else book_ts,
        balance=SimpleNamespace(
            total_balance=equity,
            unrealized_pnl=0.0,
            sync_ok=sync_ok,
            timestamp=now if bal_ts is None else bal_ts,
        ),
        exchange_positions=dict(positions or {}),
        trades=[],
        agents={},
    )
    return SimpleNamespace(_state=st, _dir=str(tmp_path))


def pos(sym, side, qty, mark, *, entry=None, iso=0.0, margin_type="cross", update_ms=0):
    return {
        "symbol": sym,
        "side": side,
        "quantity": qty,
        "entry_price": entry or mark,
        "mark_price": mark,
        "isolated_margin": iso,
        "margin_type": margin_type,
        "update_time": update_ms,
    }


def stop(sym, side, trigger, qty, *, hedge=True, close_all=False, algo_id=1, typ="STOP_MARKET", **kw):
    o = {
        "symbol": sym,
        "algoId": algo_id,
        "orderType": typ,
        "side": "SELL" if side == "LONG" else "BUY",
        "positionSide": side if hedge else "BOTH",
        "closePosition": close_all,
        "triggerPrice": trigger,
        "quantity": qty,
        "workingType": "CONTRACT_PRICE",
    }
    if not hedge:
        o["reduceOnly"] = True
    o.update(kw)
    return o


def admit(w, tmp_path, key, sym="AUSDT", side="LONG", engine="MR", risk=1.0, **kw):
    return prb.admit_new_risk(
        key=key, symbol=sym, side=side, engine=engine, planned_risk=risk,
        state_writer=w, state_dir=tmp_path, **kw,
    )


def ledger(tmp_path):
    return json.loads((tmp_path / prb.LEDGER_NAME).read_text(encoding="utf-8"))


# --- costs -----------------------------------------------------------------
def test_planned_risk_includes_entry_and_stop_costs():
    r = prb.planned_risk_usd(100.0, 99.0, 10.0)
    assert abs(r - 10.0 * (1.0 + 100 * 0.001 + 99 * 0.001)) < 1e-9
    assert abs(prb.max_qty_for_risk(100.0, 99.0, r) - 10.0) < 1e-9
    # A done fill already contains its slippage: only fees remain on the entry side.
    assert prb.filled_risk_usd(100.0, 99.0, 10.0) < r


# --- stop recognition ------------------------------------------------------
def test_hedge_mode_stop_needs_position_side_not_reduce_only():
    o = stop("AUSDT", "LONG", 9.5, 10.0, hedge=True)
    assert "reduceOnly" not in o
    assert prb.stop_coverage([o], side="LONG", qty=10.0, mark=10.0, hedge=True)["status"] == prb.STOP_CONFIRMED
    # Same order against a one-way account is not a close-only stop.
    assert prb.stop_coverage([o], side="LONG", qty=10.0, mark=10.0, hedge=False)["status"] == prb.STOP_NONE


def test_one_way_stop_needs_both_and_reduce_only():
    o = stop("AUSDT", "LONG", 9.5, 10.0, hedge=False)
    assert prb.stop_coverage([o], side="LONG", qty=10.0, mark=10.0, hedge=False)["status"] == prb.STOP_CONFIRMED
    no_ro = dict(o, reduceOnly=False)
    assert prb.stop_coverage([no_ro], side="LONG", qty=10.0, mark=10.0, hedge=False)["status"] == prb.STOP_NONE
    assert prb.stop_coverage([o], side="LONG", qty=10.0, mark=10.0, hedge=True)["status"] == prb.STOP_NONE


def test_unknown_position_mode_is_unknown_not_naked():
    o = stop("AUSDT", "LONG", 9.5, 10.0)
    assert prb.stop_coverage([o], side="LONG", qty=10.0, mark=10.0, hedge=None)["status"] == prb.STOP_UNKNOWN


def test_take_profit_trailing_and_stop_limit_are_not_guaranteed_stops():
    tp = stop("AUSDT", "LONG", 9.5, 10.0, typ="TAKE_PROFIT_MARKET", algo_id=2)
    tr = stop("AUSDT", "LONG", 9.5, 10.0, typ="TRAILING_STOP_MARKET", algo_id=3)
    lim = stop("AUSDT", "LONG", 9.5, 10.0, typ="STOP", algo_id=4)
    cov = prb.stop_coverage([tp, tr, lim], side="LONG", qty=10.0, mark=10.0, hedge=True)
    assert cov["status"] == prb.STOP_NONE
    assert any("stop_limit_not_guaranteed" in r for r in cov["rejected"])


def test_stop_on_favourable_side_is_rejected():
    o = stop("AUSDT", "SHORT", 9.5, 10.0)
    cov = prb.stop_coverage([o], side="SHORT", qty=10.0, mark=10.0, hedge=True)
    assert cov["status"] == prb.STOP_NONE and any("not_adverse" in r for r in cov["rejected"])


def test_same_order_in_both_books_is_counted_once():
    o = stop("AUSDT", "LONG", 9.5, 6.0, algo_id=7)
    cov = prb.stop_coverage([o, dict(o)], side="LONG", qty=10.0, mark=10.0, hedge=True)
    assert cov["status"] == prb.STOP_PARTIAL and abs(cov["covered"] - 6.0) < 1e-12
    two = [o, stop("AUSDT", "LONG", 9.4, 4.0, algo_id=8)]
    cov2 = prb.stop_coverage(two, side="LONG", qty=10.0, mark=10.0, hedge=True)
    assert cov2["status"] == prb.STOP_CONFIRMED and cov2["trigger"] == 9.4


def test_prior_lifecycle_order_is_not_counted():
    old = stop("AUSDT", "LONG", 9.5, 10.0, createTime=1_000_000)
    cov = prb.stop_coverage([old], side="LONG", qty=10.0, mark=10.0, hedge=True, lifecycle_start=1_000_000.0)
    assert cov["status"] == prb.STOP_NONE and any("prior_lifecycle" in r for r in cov["rejected"])


# --- headroom --------------------------------------------------------------
def test_headroom_counts_mark_to_confirmed_stop(tmp_path):
    w = writer(tmp_path, equity=280.0, peak=300.0, positions={"A": pos("AUSDT", "SHORT", 10.0, 10.0)})
    prb.note_book_stops(w, [], [stop("AUSDT", "SHORT", 10.5, 10.0)], hedge=True)
    v = prb.compute_headroom(w, tmp_path)
    assert v.ok and not v.block_reason()
    expect_book = 0.5 * 10 + 10 * 10.5 * 0.001
    assert v.rows[0].basis == "STOP"
    assert abs(v.book_loss - expect_book) < 1e-9
    assert abs(v.headroom - (280.0 - 225.0 - expect_book - 1.5)) < 1e-9  # buffer from the 300 peak
    assert v.equity_ts > 0 and v.book_ts > 0 and v.peak == 300.0 and v.rows[0].stop_ts > 0


@pytest.mark.parametrize("orders,algos", [(None, []), ([], None)])
def test_unconfirmed_protection_blocks_new_risk(tmp_path, orders, algos):
    w = writer(tmp_path, equity=280.0, positions={"A": pos("AUSDT", "LONG", 10.0, 10.0)})
    prb.note_book_stops(w, orders, algos, hedge=True)
    v = prb.compute_headroom(w, tmp_path)
    assert v.rows[0].basis.startswith("UNCONFIRMED_ESTIMATE")
    ok, why, _ = admit(w, tmp_path, "K1", sym="BUSDT", risk=0.01)
    assert not ok and "PROTECTION_UNCONFIRMED(AUSDT:LONG" in why


def test_confirmed_algo_stop_survives_regular_book_timeout(tmp_path):
    w = writer(tmp_path, equity=280.0, positions={"A": pos("AUSDT", "LONG", 10.0, 10.0)})
    prb.note_book_stops(
        w,
        None,
        [stop("AUSDT", "LONG", 9.5, 10.0)],
        hedge=True,
        now=100.0,
    )
    note = prb.confirmed_stop("AUSDT", "LONG", now=100.0)
    assert note["status"] == prb.STOP_CONFIRMED
    assert note["trigger"] == 9.5


def test_transient_unknown_keeps_fresh_confirmation_without_extending_ttl(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_RISK_STOP_NOTE_STALE_S", "180")
    w = writer(tmp_path, equity=280.0, positions={"A": pos("AUSDT", "LONG", 10.0, 10.0)})
    prb.note_book_stops(w, [], [stop("AUSDT", "LONG", 9.5, 10.0)], hedge=True, now=100.0)
    prb.note_book_stops(w, None, None, hedge=True, now=200.0)
    assert prb.confirmed_stop("AUSDT", "LONG", now=200.0)["status"] == prb.STOP_CONFIRMED
    prb.note_book_stops(w, None, None, hedge=True, now=281.0)
    assert prb.confirmed_stop("AUSDT", "LONG", now=281.0)["status"] == prb.STOP_UNKNOWN


def test_partial_stop_quantity_blocks_new_risk(tmp_path):
    w = writer(tmp_path, positions={"A": pos("AUSDT", "LONG", 10.0, 10.0)})
    prb.note_book_stops(w, [], [stop("AUSDT", "LONG", 9.5, 4.0)], hedge=True)
    ok, why, _ = admit(w, tmp_path, "K1", sym="BUSDT", risk=0.01)
    assert not ok and "PARTIAL" in why


@pytest.mark.parametrize(
    "kw,reason",
    [
        ({"book": "UNKNOWN"}, "POSITIONS_BOOK"),
        ({"sync_ok": False}, "BALANCE_SYNC_FAILED"),
        ({"bal_ts": 1.0}, "BALANCE_STALE"),
        ({"peak": 0.0}, "PEAK_UNKNOWN"),
    ],
)
def test_headroom_fails_closed(tmp_path, kw, reason):
    w = writer(tmp_path, **kw)
    ok, why, _ = admit(w, tmp_path, "K1")
    assert not ok and reason in why


def test_unreadable_ledger_fails_closed(tmp_path):
    w = writer(tmp_path)
    (tmp_path / prb.LEDGER_NAME).write_text("{broken", encoding="utf-8")
    ok, why, _ = admit(w, tmp_path, "K1")
    assert not ok and "RISK_LEDGER_UNREADABLE" in why


def test_below_kill_line_rejects_everything(tmp_path):
    w = writer(tmp_path, equity=226.0, peak=289.41)
    assert admit(w, tmp_path, "K1", risk=0.5)[0]
    w2 = writer(tmp_path, equity=217.0, peak=289.41)
    ok2, why2, _ = admit(w2, tmp_path, "K2", sym="BUSDT", risk=0.01)
    assert not ok2 and why2.startswith("PortfolioHeadroom")


def test_headroom_does_not_size_by_default(tmp_path):
    w = writer(tmp_path, equity=238.0, peak=289.41)  # headroom ~19.5
    assert not prb.headroom_gates_size()
    assert admit(w, tmp_path, "A", risk=15.0)[0]
    assert admit(w, tmp_path, "B", sym="BUSDT", side="SHORT", risk=15.0)[0]
    assert prb.compute_headroom(w, tmp_path).headroom < 0


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_unconfirmed_protection_still_blocks_with_gate_off(tmp_path, side):
    w = writer(tmp_path, equity=280.0, positions={"A": pos("AUSDT", side, 10.0, 10.0)})
    prb.note_book_stops(w, [], [], hedge=True)
    ok, why, _ = admit(w, tmp_path, "K1", sym="BUSDT", risk=0.01)
    assert not ok and f"PROTECTION_UNCONFIRMED(AUSDT:{side}" in why


def test_reservations_are_durable_and_shared_across_engines(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_RISK_HEADROOM_SIZE_GATE", "1")
    w = writer(tmp_path)  # line 225, buffer 1.5 -> headroom 73.5
    assert admit(w, tmp_path, "A", risk=50.0)[0]
    prb.reset_for_tests()
    ok2, why2, _ = admit(w, tmp_path, "B", sym="BUSDT", side="SHORT", engine="TREND", risk=30.0)
    assert not ok2 and why2.startswith("PortfolioHeadroom")
    assert admit(w, tmp_path, "C", sym="CUSDT", side="SHORT", engine="FAST_PROBE", risk=20.0)[0]


def test_ledger_write_failure_rejects_admission(tmp_path, monkeypatch):
    w = writer(tmp_path)

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(prb, "_save", boom)
    ok, why, _ = admit(w, tmp_path, "A", risk=1.0)
    assert not ok and why == "RiskBudget:LEDGER_WRITE_FAILED"
    monkeypatch.undo()
    assert not (tmp_path / prb.LEDGER_NAME).exists()


# --- trend throttle --------------------------------------------------------
def test_reject_ack_releases_and_unthrottles(tmp_path):
    w = writer(tmp_path)
    assert admit(w, tmp_path, "T1", side="SHORT", engine="TREND")[0]
    ok2, why2, _ = admit(w, tmp_path, "T2", sym="BUSDT", side="SHORT", engine="TREND")
    assert not ok2 and why2.startswith("TrendThrottle:opens")
    assert prb.release_reservation(tmp_path, "T1", why="ORDER_REJECTED")
    assert admit(w, tmp_path, "T3", sym="BUSDT", side="SHORT", engine="TREND")[0]


def test_trend_window_counts_fast_probe_and_survives_restart(tmp_path):
    w = writer(tmp_path)
    assert admit(w, tmp_path, "F1", engine="FAST_PROBE", risk=1.1, allowed=1.1)[0]
    prb.transfer_fill(tmp_path, "F1", filled_qty=1.0, avg_price=10.0, done=True, stop=9.0)
    w._state.exchange_positions = {"A": pos("AUSDT", "LONG", 1.0, 10.0)}
    prb.note_book_stops(w, [], [stop("AUSDT", "LONG", 9.0, 1.0)], hedge=True)
    ok2, why2, _ = admit(w, tmp_path, "T2", sym="BUSDT", side="SHORT", engine="TREND")
    assert not ok2 and why2.startswith("TrendThrottle:opens")


def test_trend_same_side_cap_counts_live_and_inflight(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_TREND_MAX_OPENS_PER_WINDOW", "0")
    t0 = 1_000_000.0
    w = writer(tmp_path, bal_ts=t0)
    for i, sym in enumerate(("AUSDT", "BUSDT")):
        assert admit(w, tmp_path, f"T{i}", sym=sym, side="SHORT", engine="TREND", now=t0 + i)[0]
    ok3, why3, _ = admit(w, tmp_path, "T3", sym="CUSDT", side="SHORT", engine="TREND", now=t0 + 3)
    assert not ok3 and "same_side" in why3
    assert admit(w, tmp_path, "T4", sym="CUSDT", side="LONG", engine="TREND", now=t0 + 4)[0]


def test_trend_episode_loss_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_TREND_MAX_OPENS_PER_WINDOW", "0")
    monkeypatch.setenv("V5_TREND_MAX_SAME_SIDE", "0")
    t0 = time.time()
    w = writer(tmp_path, equity=300.0, bal_ts=t0)
    assert admit(w, tmp_path, "T1", side="SHORT", engine="TREND", now=t0)[0]
    prb.release_reservation(tmp_path, "T1", why="NEVER_ACCEPTED")
    w._state.trades.append(SimpleNamespace(symbol="AUSDT", side="SHORT", opened_at=t0 + 2, pnl_usd=-5.5, fee_usd=0.6))
    ok2, why2, _ = admit(w, tmp_path, "T2", sym="BUSDT", side="SHORT", engine="TREND", now=t0 + 10)
    assert not ok2 and "episode_loss" in why2
    assert admit(w, tmp_path, "T3", sym="BUSDT", side="LONG", engine="TREND", now=t0 + 11)[0]


def test_rekey_moves_reservation_and_trend_open(tmp_path):
    w = writer(tmp_path)
    admit(w, tmp_path, "PENDING|A", engine="TREND", risk=2.0)
    assert prb.rekey_reservation(tmp_path, "PENDING|A", "V5O_1")
    doc = ledger(tmp_path)
    assert list(doc["reservations"]) == ["V5O_1"]
    assert doc["trend_opens"][0]["key"] == "V5O_1"


# --- risk ownership: reservation -> position row -----------------------------
def test_transfer_is_idempotent_and_partial_keeps_remainder(tmp_path):
    w = writer(tmp_path)
    assert admit(w, tmp_path, "O1", risk=10.0, qty=10.0, entry=10.0, stop=9.0, allowed=10.0)[0]
    prb.mark_reservation(tmp_path, "O1", prb.ST_SUBMITTED)
    prb.transfer_fill(tmp_path, "O1", filled_qty=4.0, avg_price=10.0, done=False)
    prb.transfer_fill(tmp_path, "O1", filled_qty=4.0, avg_price=10.0, done=False)
    doc = ledger(tmp_path)
    assert doc["positions"]["AUSDT|LONG"]["qty"] == 4.0
    assert abs(doc["reservations"]["O1"]["risk_usd"] - 6.0) < 1e-9
    prb.transfer_fill(tmp_path, "O1", filled_qty=10.0, avg_price=10.0, done=True)
    doc = ledger(tmp_path)
    assert doc["positions"]["AUSDT|LONG"]["qty"] == 10.0
    assert "O1" not in doc["reservations"]


def test_confirmed_stop_never_releases_a_reservation(tmp_path):
    w = writer(tmp_path)
    assert admit(w, tmp_path, "O1", risk=5.0, qty=10.0, entry=10.0, stop=9.5)[0]
    prb.mark_reservation(tmp_path, "O1", prb.ST_SUBMITTED)
    w._state.exchange_positions = {"A": pos("AUSDT", "LONG", 10.0, 10.0)}
    w._state.positions_book_ts = time.time() + 5
    prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=[stop("AUSDT", "LONG", 9.5, 10.0)], hedge=True)
    doc = ledger(tmp_path)
    assert "O1" in doc["reservations"]
    assert "AUSDT|LONG" not in doc["positions"]  # owned by the reservation until transfer


def test_unconfirmed_after_transfer_still_blocks(tmp_path):
    w = writer(tmp_path)
    assert admit(w, tmp_path, "O1", risk=5.0, qty=10.0, entry=10.0, stop=9.5)[0]
    prb.mark_reservation(tmp_path, "O1", prb.ST_SUBMITTED)
    prb.transfer_fill(tmp_path, "O1", filled_qty=10.0, avg_price=10.0, done=True)
    v = prb.compute_headroom(w, tmp_path)
    assert v.rows and v.rows[0].source == "LEDGER"
    assert "PROTECTION_UNCONFIRMED(AUSDT:LONG" in v.block_reason()


def test_over_budget_fill_opens_breach_until_position_gone(tmp_path):
    w = writer(tmp_path)
    assert admit(w, tmp_path, "O1", risk=5.0, qty=10.0, entry=10.0, stop=9.5, allowed=5.0)[0]
    res = prb.transfer_fill(tmp_path, "O1", filled_qty=10.0, avg_price=10.2, done=True)
    assert res["over_budget"]
    w._state.exchange_positions = {"A": pos("AUSDT", "LONG", 10.0, 10.2)}
    prb.note_book_stops(w, [], [stop("AUSDT", "LONG", 9.5, 10.0)], hedge=True)
    v = prb.compute_headroom(w, tmp_path)
    assert "BREACH_OPEN" in v.block_reason()


def _breached(tmp_path, side):
    sgn = 1.0 if side == "LONG" else -1.0
    w = writer(tmp_path)
    assert admit(w, tmp_path, "O1", side=side, risk=5.0, qty=10.0, entry=10.0, stop=10.0 - sgn * 0.5, allowed=5.0)[0]
    assert prb.transfer_fill(tmp_path, "O1", filled_qty=10.0, avg_price=10.0 + sgn * 0.2, done=True)["over_budget"]
    w._state.exchange_positions = {"A": pos("AUSDT", side, 10.0, 10.0 + sgn * 0.2)}
    return w, sgn


def _sync(w, tmp_path, side, trigger, qty=10.0):
    return prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=[stop("AUSDT", side, trigger, qty)], hedge=True)


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_breach_cleared_once_confirmed_stop_bounds_risk(tmp_path, side):
    w, sgn = _breached(tmp_path, side)
    out = _sync(w, tmp_path, side, 10.0 - sgn * 0.25)
    assert out["breach_cleared"] and not ledger(tmp_path)["breaches"]
    assert "BREACH_OPEN" not in prb.compute_headroom(w, tmp_path).block_reason()


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_breach_kept_while_stop_still_too_wide(tmp_path, side):
    w, sgn = _breached(tmp_path, side)
    assert not _sync(w, tmp_path, side, 10.0 - sgn * 0.5)["breach_cleared"]
    assert "BREACH_OPEN" in prb.compute_headroom(w, tmp_path).block_reason()


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_breach_cleared_when_confirmed_stop_within_fee_noise_tol(tmp_path, side, monkeypatch):
    """Live sticky case: fill a few cents over allowed; confirmed stop still ~3% over —
    without tol the whole book stays BREACH_OPEN for hours."""
    monkeypatch.setenv("V5_RISK_BREACH_CLEAR_TOL_PCT", "0.03")
    monkeypatch.setenv("V5_RISK_BREACH_CLEAR_TOL_USD", "0.25")
    w, sgn = _breached(tmp_path, side)
    # LONG fill 10.2 + trigger 9.70 → loss 0.50 → risk≈5.15 (>allowed=5, <=5*1.03).
    out = _sync(w, tmp_path, side, 10.0 - sgn * 0.30)
    assert out["breach_cleared"] and not ledger(tmp_path)["breaches"]
    assert "BREACH_OPEN" not in prb.compute_headroom(w, tmp_path).block_reason()


@pytest.mark.parametrize("side", ["LONG", "SHORT"])
def test_breach_kept_when_stop_covers_part_of_position(tmp_path, side):
    w, sgn = _breached(tmp_path, side)
    assert not _sync(w, tmp_path, side, 10.0 - sgn * 0.25, qty=5.0)["breach_cleared"]
    assert ledger(tmp_path)["breaches"]


class TradesClient:
    hedge_mode = True

    def __init__(self, trades=None, fail=False):
        self.trades = list(trades or [])
        self.fail = fail

    async def get_user_trades(self, symbol, limit=20, *, start_time_ms=None, end_time_ms=None, from_id=None):
        if self.fail:
            raise RuntimeError("timeout")
        return [t for t in self.trades if t["symbol"] == symbol and (start_time_ms is None or t["time"] >= start_time_ms)]


def close_fill(sym, side, qty, t, pnl=-5.0, fee=0.05, oid=900):
    return {"symbol": sym, "side": "SELL" if side == "LONG" else "BUY", "positionSide": side, "qty": qty,
            "time": int(t * 1000), "realizedPnl": pnl, "commission": fee, "orderId": oid}


def _flat_setup(tmp_path):
    t0 = time.time()
    w = writer(tmp_path, bal_ts=t0, book_ts=t0)
    w._state.exchange_positions = {"A": pos("AUSDT", "LONG", 10.0, 10.0)}
    prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=[stop("AUSDT", "LONG", 9.5, 10.0)], hedge=True, now=t0)
    assert "AUSDT|LONG" in ledger(tmp_path)["positions"]
    w._state.exchange_positions = {}
    return t0, w


def _flat_pass(w, tmp_path, t, *, bal=None, client=None):
    w._state.positions_book_ts = t
    if bal is not None:
        w._state.balance.timestamp = bal
    if client is not None:
        asyncio.run(prb.collect_close_evidence(client, tmp_path, now=t))
    prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=[], hedge=True, now=t)
    return "AUSDT|LONG" in ledger(tmp_path)["positions"]


def test_row_dropped_only_with_close_fills_two_snapshots_and_later_balance(tmp_path):
    t0, w = _flat_setup(tmp_path)
    fills = TradesClient([close_fill("AUSDT", "LONG", 10.0, t0 + 8)])
    assert _flat_pass(w, tmp_path, t0 + 10, client=fills)            # first flat snapshot
    assert _flat_pass(w, tmp_path, t0 + 20, bal=t0 + 9, client=fills)  # balance not after fill+settle
    assert not _flat_pass(w, tmp_path, t0 + 30, bal=t0 + 25, client=fills)
    assert not ledger(tmp_path)["positions"]


def test_settled_flat_book_drops_row_without_close_fills(tmp_path):
    t0, w = _flat_setup(tmp_path)
    assert _flat_pass(w, tmp_path, t0 + 10, bal=t0 + 10, client=TradesClient([]))
    assert not _flat_pass(w, tmp_path, t0 + 20, bal=t0 + 20, client=TradesClient(fail=True))
    assert not ledger(tmp_path)["positions"]


def test_flat_drop_sees_closes_before_the_last_qty_bump(tmp_path):
    t0, w = _flat_setup(tmp_path)
    doc = ledger(tmp_path)
    row = doc["positions"]["AUSDT|LONG"]
    row["lifecycle_start"] = t0
    row["created"] = t0
    row["qty_ts"] = t0 + 100
    prb._save(tmp_path, doc)
    fills = TradesClient([close_fill("AUSDT", "LONG", 10.0, t0 + 8)])
    assert _flat_pass(w, tmp_path, t0 + 110, client=fills)
    assert not _flat_pass(w, tmp_path, t0 + 140, bal=t0 + 20, client=fills)
    assert not ledger(tmp_path)["positions"]


def test_partial_close_fills_do_not_keep_a_settled_flat_row(tmp_path):
    t0, w = _flat_setup(tmp_path)
    fills = TradesClient([close_fill("AUSDT", "LONG", 4.0, t0 + 8)])
    assert _flat_pass(w, tmp_path, t0 + 10, client=fills)
    assert not _flat_pass(w, tmp_path, t0 + 20, bal=t0 + 20, client=fills)
    assert not ledger(tmp_path)["positions"]


def _ghost(tmp_path, t0, *, book_ts, bal_ts, flat_seen):
    """Exchange-flat ledger row whose stop is marked confirmed but covers only part of qty."""
    w = writer(tmp_path, equity=300.0, bal_ts=bal_ts, book_ts=book_ts)
    (tmp_path / prb.LEDGER_NAME).write_text(json.dumps({
        "reservations": {},
        "trend_opens": [],
        "breaches": {},
        "positions": {
            "AUSDT|LONG": {
                "symbol": "AUSDT",
                "side": "LONG",
                "qty": 10.0,
                "avg": 10.0,
                "last_mark": 10.0,
                "stop_status": "CONFIRMED",
                "stop_trigger": 9.5,
                "stop_covered": 4.0,
                "stop_close_all": False,
                "flat_seen": flat_seen,
            }
        },
    }), encoding="utf-8")
    return w


def test_partial_cover_flat_ghost_blocks_on_the_first_snapshot(tmp_path):
    t0 = time.time()
    w = _ghost(tmp_path, t0, book_ts=t0, bal_ts=t0, flat_seen=t0)
    v = prb.compute_headroom(w, tmp_path, now=t0)
    assert "PROTECTION_UNCONFIRMED(AUSDT:LONG:CONFIRMED" in v.block_reason()
    assert v.book_loss > 50.0


def test_settled_partial_cover_flat_ghost_does_not_block_new_risk(tmp_path):
    t0 = time.time()
    w = _ghost(tmp_path, t0, book_ts=t0 + 40, bal_ts=t0 + 30, flat_seen=t0)
    v = prb.compute_headroom(w, tmp_path, now=t0 + 40)
    assert v.block_reason() == ""
    assert v.rows == [] and v.book_loss == 0.0
    assert "AUSDT|LONG" in ledger(tmp_path)["positions"]
    assert admit(w, tmp_path, "K1", sym="BUSDT", risk=0.01, now=t0 + 40)[0]


def test_flat_ghost_blocks_until_balance_is_after_the_flat_snapshot(tmp_path):
    t0 = time.time()
    w = _ghost(tmp_path, t0, book_ts=t0 + 40, bal_ts=t0, flat_seen=t0)
    v = prb.compute_headroom(w, tmp_path, now=t0 + 40)
    assert "PROTECTION_UNCONFIRMED(AUSDT:LONG:CONFIRMED" in v.block_reason()


def test_live_partial_cover_still_blocks_when_flat_seen_is_stale(tmp_path):
    t0 = time.time()
    w = _ghost(tmp_path, t0, book_ts=t0 + 40, bal_ts=t0 + 30, flat_seen=t0)
    w._state.exchange_positions = {"A": pos("AUSDT", "LONG", 10.0, 10.0)}
    v = prb.compute_headroom(w, tmp_path, now=t0 + 40)
    assert "PROTECTION_UNCONFIRMED(AUSDT:LONG" in v.block_reason()


def test_shrink_follows_exchange_after_two_snapshots_without_fills(tmp_path):
    t0 = time.time()
    w = writer(tmp_path, bal_ts=t0, book_ts=t0)
    w._state.exchange_positions = {"A": pos("AUSDT", "LONG", 10.0, 10.0)}
    prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=[], hedge=True, now=t0)
    w._state.exchange_positions = {"A": pos("AUSDT", "LONG", 6.0, 10.0)}
    w._state.positions_book_ts = t0 + 10
    w._state.balance.timestamp = t0 + 10
    prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=[], hedge=True, now=t0 + 10)
    assert ledger(tmp_path)["positions"]["AUSDT|LONG"]["qty"] == 10.0
    w._state.positions_book_ts = t0 + 20
    w._state.balance.timestamp = t0
    prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=[], hedge=True, now=t0 + 20)
    assert ledger(tmp_path)["positions"]["AUSDT|LONG"]["qty"] == 10.0
    w._state.balance.timestamp = t0 + 20
    prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=[], hedge=True, now=t0 + 20)
    assert ledger(tmp_path)["positions"]["AUSDT|LONG"]["qty"] == 6.0


def test_ledger_surplus_does_not_make_a_covered_live_position_naked(tmp_path):
    t0 = time.time()
    w = writer(tmp_path, bal_ts=t0, book_ts=t0, positions={"A": pos("AUSDT", "LONG", 6.0, 10.0)})
    (tmp_path / prb.LEDGER_NAME).write_text(json.dumps({
        "reservations": {},
        "trend_opens": [],
        "breaches": {},
        "positions": {"AUSDT|LONG": {"symbol": "AUSDT", "side": "LONG", "qty": 10.0, "avg": 10.0}},
    }), encoding="utf-8")
    prb.note_book_stops(w, [], [stop("AUSDT", "LONG", 9.5, 6.0)], hedge=True, now=t0)
    v = prb.compute_headroom(w, tmp_path, now=t0)
    assert v.block_reason() == ""
    assert v.rows[0].qty == 6.0


def test_never_submitted_reservation_released_after_grace(tmp_path):
    t0 = time.time()
    w = writer(tmp_path, bal_ts=t0)
    assert admit(w, tmp_path, "PENDING|X", risk=1.0, now=t0)[0]
    out = prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=[], hedge=True, now=t0 + 10)
    assert out["released"] == []
    out = prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=[], hedge=True, now=t0 + 200)
    assert out["released"] == ["PENDING|X:NEVER_SUBMITTED"]


def test_submitted_reservation_not_released_by_flat_book(tmp_path):
    t0 = time.time()
    w = writer(tmp_path, bal_ts=t0)
    assert admit(w, tmp_path, "V5O_1", risk=1.0, now=t0)[0]
    prb.mark_reservation(tmp_path, "V5O_1", prb.ST_UNKNOWN, now=t0)
    for k in range(5):
        w._state.positions_book_ts = t0 + 500 * (k + 1)
        w._state.balance.timestamp = t0 + 500 * (k + 1)
        prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=[], hedge=True, now=t0 + 500 * (k + 1))
    assert "V5O_1" in ledger(tmp_path)["reservations"]
